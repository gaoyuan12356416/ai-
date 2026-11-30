"""Notify shared dispatch after the owning cover transaction commits."""
import http.client
import json
import logging
import os


def offer_if_queued(task):
    if task.get("status") != "queued_generation" or os.getenv("PIPELINE_YOUTUBE_DISPATCH_ENABLED") != "1":
        return
    # The coordinator rereads the canonical task. The normal collector also
    # reconciles it if this notification is lost or overlaps a worker claim.
    connection = http.client.HTTPConnection("127.0.0.1", 18846, timeout=3)
    try:
        connection.request("POST", "/internal/pipeline/admin/offer-youtube-cover",
                           body=json.dumps({"task_id": task["id"]}),
                           headers={"Content-Type": "application/json",
                                    "Authorization": "Bearer " + os.getenv("PIPELINE_DISPATCH_INTERNAL_TOKEN", "")})
        response = connection.getresponse()
        if response.status != 200:
            logging.warning("YouTube cover dispatch deferred task=%s http=%d", task["id"], response.status)
    except (OSError, http.client.HTTPException) as error:
        logging.warning("YouTube cover dispatch deferred task=%s error=%s", task["id"], type(error).__name__)
    finally:
        connection.close()
