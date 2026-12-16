"""Use the channel pool's scoped backups, drains and trigger checks."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('channel_deploy', HERE.parent/'youtube-channel-pool-20261214/deploy.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
deploy.HERE = HERE
deploy.NEW = ['features/youtube_auto_publish/pool_titles.py']

if __name__ == '__main__':
    deploy.main()
