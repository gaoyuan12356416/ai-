"Install this release using the channel-pool deployer's checksum, drain and rollback workflow."
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('channel_deploy',HERE.parent/'youtube-channel-pool-20261214/deploy.py')
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)
deploy.HERE = HERE
deploy.NEW = ['features/youtube_auto_publish/'+name+'.py' for name in
              ('pool_history','pool_profiles','global_pool','global_planner')]
deploy.NEW.extend(['static/youtube-global-pool.css','static/youtube-global-pool.js'])

if __name__ == '__main__':
    deploy.main()
