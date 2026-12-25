"""Render the H5 companion from trusted, frozen public-link fields only."""
import re
from urllib.parse import urlencode

def destination(content_id, campaign_id):
    for value in (content_id, campaign_id):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value):
            raise ValueError('invalid frozen link field')
    query=urlencode([('pixel_id','1180537561309413'),('c','gyshemei'),('af_c_id',campaign_id)])
    return 'https://popsreel.com/series/'+content_id+'/1?'+query
