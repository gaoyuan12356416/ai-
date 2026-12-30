"""Adapt only signed NetShort editor outputs to the native two-stage selector."""
from decimal import Decimal
from features.maiya_client import call, PRODUCT
from features.x_auto_posts.repositories import DramaSourceRow, MaterialSourceRow, MetricWindowSnapshot


class Source:
    def __init__(self, original, request):
        self.original=original
        self.request=request
        self.rows=[]

    def __getattr__(self,name):
        return getattr(self.original,name)

    def list_drama_rows(self, *, language, **filters):
        from features.maiya_x_labels import metadata
        from features.x_tag_revenue import taxonomy
        self.rows=call('x','catalog',language=language,template=self.request.template_id)
        self.labels={}
        unique={}
        for row in self.rows:
            cid=row['cid']
            self.labels[cid]=metadata(row['tags'],taxonomy)
            unique[cid]=DramaSourceRow(cid,cid,row['series_code'],language,'netshort',
                      row['published'],3731,1,row['title'],PRODUCT,'netshort')
        return list(unique.values())

    def list_material_rows(self, *, content_id, language, products, **kwargs):
        return [MaterialSourceRow(r['material_id'],r['cid'],language,PRODUCT,2,0,r['url'],r['name'],
                Decimal(r['duration_ms'])/1000,0,uploaded_at=r['uploaded']) for r in self.rows
                if r['cid']==content_id and r['language']==language and PRODUCT in products]

    def load(self, *, platform, metric_dates, content_ids):
        # Never attach another app's ad metrics to a coincident numerical story ID.
        return MetricWindowSnapshot(platform,tuple(metric_dates),{}, {})
