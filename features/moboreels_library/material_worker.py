"""Persistent MoboBoost importer. The HTTP process only enqueues requests."""
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import signal
import threading
import time

from .material_download import cleanup, download, DownloadError, TransferInterrupted
from .material_intake import IntakeError, MaterialIntake
from .material_jobs import MaterialJobs
from .material_provider import LoginNeeded, MoboBoost, ProviderError, RateLimited, Unavailable
from .material_ratio import ratio_counts, select_assets
from .settings import Settings

LOG = logging.getLogger(__name__)


class Importer:
    def __init__(self, jobs, provider, intake):
        self.jobs = jobs
        self.provider = provider
        self.intake = intake
        self.stop = threading.Event()
        self.owners = {}
        self.owners_lock = threading.Lock()
        self.download_after = 0.

    def _owner(self, run):
        with self.owners_lock:
            key = run['id']
            if key not in self.owners:
                self.owners[key] = self.intake.initiator(run['actor'])
                if len(self.owners) > 512:
                    self.owners.pop(next(iter(self.owners)))
            return self.owners[key]

    def list_run(self, run):
        try:
            self._owner(run)
            assets = self.provider.list_assets(run)
            chosen = select_assets(assets, run.get('ratio', 'all'))
            self.jobs.set_assets(run['id'], chosen, ratio_counts=ratio_counts(assets))
        except (LoginNeeded, RateLimited) as exc:
            self.jobs.defer_run(run['id'], str(exc), 300 if isinstance(exc, LoginNeeded) else exc.delay)
        except Unavailable as exc:
            self.jobs.fail_run(run['id'], str(exc), 'unavailable')
        except (ProviderError, IntakeError) as exc:
            self.jobs.fail_run(run['id'], str(exc))
        except Exception as exc:
            LOG.error('List %s: %s', run['id'], type(exc).__name__)
            self.jobs.fail_run(run['id'], '读取投放素材清单失败，请稍后重试')

    def _cleanup(self, item):
        try:
            cleanup(self.jobs.root, item)
        except OSError:
            LOG.warning('Local cleanup pending for item %s', item['id'])

    def reconcile(self, item):
        # No path from an ambiguous submission to a second POST.
        rid = item.get('receipt_id') or ''
        duplicate = item['stage'] == 'duplicate'
        try:
            mid, receipt, error = self.intake.formal(item['request'], rid, existing=duplicate)
        except Exception as exc:
            LOG.warning('Read receipt %s: %s', item['id'], type(exc).__name__)
            self.jobs.checking(item, rid, '暂时无法查询正式记录，稍后继续核对', delay=60)
            return
        if mid:
            self.jobs.ready(item, mid, receipt, skipped=duplicate)
            self._cleanup(item)
        else:
            self.jobs.checking(item, rid, error or '等待自定义素材库确认', delay=30)

    def prepare(self, item):
        jobs = self.jobs
        owner = self._owner(item['run'])
        jobs.progress(item, item['received'], item['total_bytes'], 'resolving')
        path, digest, size = download(
            jobs.root, item, lambda: self.provider.resolve(item),
            lambda n, total: jobs.progress(item, n, total), self.stop.is_set)
        jobs.progress(item, size, size, 'verifying')
        req = self.intake.request(item['run'], owner, digest, item['name'])
        mid, receipt, error = self.intake.formal(req, existing=True)
        if mid:
            jobs.ready(item, mid, receipt, skipped=True)
            self._cleanup(item)
            return
        if error:
            raise IntakeError(error)
        if self.stop.is_set():
            raise InterruptedError()
        jobs.progress(item, size, size, 'uploading')
        self.intake.ensure_file(path, req, digest, size)
        if self.stop.is_set():
            raise InterruptedError()
        if not jobs.mark_submitting(item, req):
            self._cleanup(item)
            return
        state, receipt, error = self.intake.submit(req)
        if state == 'failed':
            jobs.failed(item, error)
        else:
            # Persist a returned receipt before any subsequent database/network read.
            jobs.checking(item, receipt, error, delay=0 if state in ('accepted', 'duplicate') else 15,
                          duplicate=state == 'duplicate')

    def process(self, item):
        if item['state'] == 'checking':
            self.reconcile(item)
            return
        try:
            self.prepare(item)
        except InterruptedError:
            if not self.stop.is_set():
                self.jobs.defer(item, '传输中断，稍后自动继续')
            # On service shutdown the next flock holder recovers the claim.
        except (LoginNeeded, RateLimited) as exc:
            delay = 300 if isinstance(exc, LoginNeeded) else exc.delay
            self.download_after = max(self.download_after, time.monotonic() + delay)
            self.jobs.defer(item, str(exc), delay)
        except TransferInterrupted as exc:
            retries = item.get('transfer_retries', 0)
            if retries < 2:
                self.jobs.defer(item, str(exc) + '，稍后自动续传',
                                delay=(60, 300)[retries], transfer_retry=True)
            else:
                self.jobs.failed(item, str(exc) + '，可再次补齐')
        except Exception as exc:
            LOG.warning('Material %s: %s', item['id'], type(exc).__name__)
            if item['state'] == 'checking':
                self.jobs.checking(item, item.get('receipt_id') or '', '正在核对原入库回执')
                return
            message = str(exc) if isinstance(exc, (IntakeError, ProviderError, DownloadError)) else (
                '暂存空间不足，请清理空间后重试' if getattr(exc, 'errno', None) == 28
                else '处理素材失败，请稍后重试')
            self.jobs.failed(item, message)

    def run(self):
        # A dedicated slot keeps receipts moving even during two slow transfers.
        self.jobs.recover()
        inflight = set()
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='import') as pool:
            listing = checking = None
            try:
                while not self.stop.is_set():
                    for f in list(inflight):
                        if f.done():
                            inflight.remove(f)
                            f.result()
                    if listing and listing.done():
                        listing.result()
                        listing = None
                    if checking and checking.done():
                        checking.result()
                        checking = None
                    if not listing and self.provider.can_list():
                        pending = self.jobs.claim_run()
                        if pending:
                            listing = pool.submit(self.list_run, pending)
                    if not checking:
                        pending = self.jobs.claim_item(only_checking=True)
                        if pending:
                            checking = pool.submit(self.process, pending)
                    while (len(inflight) < 2 and not self.stop.is_set()
                           and time.monotonic() >= self.download_after and self.provider.can_download()):
                        pending = self.jobs.claim_item()
                        if not pending:
                            break
                        inflight.add(pool.submit(self.process, pending))
                    self.stop.wait(1 if inflight or checking or listing else 2)
            finally:
                self.stop.set()


def main():
    import fcntl
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING, format='%(levelname)s %(message)s')
    for logger in ('qcloud_cos', 'urllib3', 'requests'):
        logging.getLogger(logger).setLevel(logging.CRITICAL)
    settings = Settings.from_env()
    jobs = MaterialJobs(settings)
    with (jobs.root / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker = Importer(jobs, MoboBoost(url_limits=lambda: jobs), MaterialIntake(settings))
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: worker.stop.set())
        worker.run()


if __name__ == '__main__':
    main()
