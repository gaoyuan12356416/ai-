"""Page-owned language routing, independent of legacy template language."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from .validation import LANGUAGE_ALIASES,LANGUAGE_RE
from .repositories import CandidateSnapshot


def page_language(value):
    text=str(value or '').strip().lower().replace('_','-')
    text=LANGUAGE_ALIASES.get(text,text)
    return text if LANGUAGE_RE.fullmatch(text) else ''


def candidate_snapshots_for_pages(config,pages,materials):
    result={}
    languages=sorted({page_language(page.language) for page in pages}-{''})
    if not languages:return result
    from features.social_material_effects.selection import pin_facebook_config
    from features.social_material_effects.percentile import enabled
    if enabled(config):
        config = pin_facebook_config(config, languages, materials.now_fn())
    # Each repository SELECT opens its own read-only connection. Bound catalog
    # fan-out independently of Page count so seven languages fit the plan lease.
    def read(language):
        from .repositories import RepositoryError
        try:
            return materials.candidate_snapshot({**config,'language':language})
        except RepositoryError as exc:
            reviews = config.get('_mobo_reviews')
            if reviews is None or (exc.status < 500 and exc.code != 'moboreels_catalog_incomplete'):
                raise
            from .upcoming import PendingRead
            reviews[language] = PendingRead({}, {}, int(materials.now_fn().timestamp()) + 300, exc.code)
            return CandidateSnapshot((),(),())

    with ThreadPoolExecutor(max_workers=min(3,len(languages))) as pool:
        snapshots=list(pool.map(read,languages))
    for language,snapshot in zip(languages,snapshots):
        # Defend against a stale or incorrectly scoped adapter response too.
        candidates=tuple(item for item in snapshot.candidates if page_language(item.language)==language)
        result[language]=replace(snapshot, candidates=candidates)
    return result
