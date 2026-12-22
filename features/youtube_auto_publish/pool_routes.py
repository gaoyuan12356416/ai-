"""Channel list access is checked by the main Cookie dispatcher."""
import logging
from urllib.parse import parse_qs

from .templates import WorkflowError

ACTIONS = frozenset(('settings', 'enable', 'pause', 'items/preview', 'items', 'move', 'remove'))


def dispatch(handler, parsed, actor, match, app):
    send = app['json_response']
    local_id, action = match.groups()
    try:
        shared = local_id == 'global-pool'
        workflow = app['get_youtube_auto_service']()
        if handler.command == 'GET' and action == 'profile' and not shared:
            from .pool_profiles import details
            result = details(workflow,actor,local_id)
        elif handler.command == 'GET' and not action:
            query = parse_qs(parsed.query, keep_blank_values=shared, max_num_fields=6)
            page = query.get('page', ['1'])[0]
            if not page.isascii() or not page.isdigit() or len(page) > 6:
                raise WorkflowError('invalid_page', '页码无效')
            state = query.get('state', ['pending'])[0]
            if shared:
                result = workflow.global_pool.listing(actor,state,int(page),
                    language_filter=query.get('language',[None])[0],
                    published_period=query.get('published_period',['all'])[0])
            else:
                result = workflow.pools.listing(actor,local_id,state,int(page))
        elif handler.command == 'POST' and action in ACTIONS:
            payload = handler._youtube_auto_json(32768)
            if payload is None:
                return
            result = (workflow.global_pool.change(actor,action,payload) if shared else
                      workflow.pools.change(actor,local_id,action,payload))
        else:
            handler.close_connection = True
            raise WorkflowError('not_found', '操作不存在', 404)
        send(handler, 200, result, no_store=True)
    except WorkflowError as exc:
        send(handler, exc.status, {'error': exc.code, 'message': str(exc)}, no_store=True)
    except Exception as exc:
        logging.error('YouTube pool request failed type=%s', type(exc).__name__)
        send(handler, 503, {'error': 'pool_unavailable', 'message': '素材池暂不可用，请刷新核对最新状态'}, no_store=True)
