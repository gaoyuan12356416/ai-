"""Workbook generated from the same immutable result as the UI, across all pages."""
import io
import xlsxwriter
from report import CATS,FILTERS,METRICS,PLATFORMS,edition

LABELS={'rounds':{'0':'未设置','1':'首发','2':'二轮','100':'FreeReels 首发'},
        'statuses':{'-2':'已删除','-1':'已下架','1':'未上架','2':'待上架','3':'已上架','4':'待下架'},
        'group':{'editor':'剪辑师','team':'运营组','initiator':'发起人'},
        'adtypes':{'0':'新增','1':'再营销'},'platforms':PLATFORMS,
        'dataType':{'0':'统一','1':'新增','2':'再营销'}}


def render(result,body):
    meta=edition(result['version'])
    f=result['filters']
    cats=[x for x in CATS if x in body.get('types',CATS)]
    if not cats:
        raise ValueError('导出前请至少勾选一个分类')
    metrics=METRICS if f.get('compare')!='1' else dict(METRICS,quality='当期超千素材数')
    sort=body.get('sort','spent')
    if sort not in [*metrics,'name','team','word']:
        raise ValueError('排序字段无效')
    rows=sorted(result['rows'],key=lambda r:(r[sort] is not None,r[sort]),reverse=body.get('desc',True))
    if not body.get('desc',True):
        rows.sort(key=lambda r:r[sort] is None)
    period=f['from']+' 至 '+f['to']
    title=LABELS['group'][f.get('group','editor')]
    summary=[]
    for key,label in FILTERS.items():
        if key not in f:
            continue
        labels=meta['users'] if key in ('editors','optimizers','owner','op') else LABELS.get(key,{})
        values=f[key] if isinstance(f[key],list) else [f[key]]
        summary.append(label+' '+ '、'.join(labels.get(v,v) for v in values))
    note='统计时间按投放日，制作和达标按创建日。跑量 > $1,000，爆款 > $10,000，按全部投放产品及平台截至 '+result['latest']+' 的累计消耗判定。'
    if f['from']<result['earliest'] or f['to']>result['latest']:
        note+=' 投放数据只覆盖 '+result['earliest']+' 至 '+result['latest']+'。'
    if result['total']['violations'] is None:
        note+=' 所选平台不含 Facebook。'
    output=io.BytesIO()
    with xlsxwriter.Workbook(output,{'constant_memory':True,'strings_to_formulas':False,'strings_to_urls':False}) as book:
        def fmt(**kw):
            return book.add_format(dict(font_name='Microsoft YaHei',font_size=10,valign='vcenter',**kw))
        heading=fmt(bg_color='#143963',font_color='white',bold=True)
        labels=fmt(bg_color='#255CA8',font_color='white',bold=True,align='center')
        small=fmt(font_color='#36516D',bg_color='#F4F8FE',text_wrap=True)
        cells={}
        for band,color in enumerate(('#FFFFFF','#F4F8FE','#DCEBFF')):
            for kind,pattern in [('text','General'),('number','#,##0'),('money','"$"#,##0.00'),('roas','0.00%')]:
                cells[band,kind]=fmt(bg_color=color,bold=band==2,num_format=pattern,font_color='#12355A')
        for detail in (False,True):
            name='分类明细' if detail else '汇总'
            sheet=book.add_worksheet(name)
            sheet.hide_gridlines(2)
            sheet.set_landscape()
            sheet.fit_to_pages(1,0)
            cols=['统计时间','人员 ID','发起人' if title=='发起人' else '剪辑师','运营组','关键词']
            widths=[28,12,17,18,18]
            if detail:
                cols.append('素材类型')
                widths.append(14)
            base=len(cols)
            cols+=list(metrics.values())
            widths += [13,17,16,16,18,18,14,16]
            if 'quality' in metrics:
                widths.append(19)
            for col,width in enumerate(widths):
                sheet.set_column(col,col,width)
            line1='剪辑师与运营组统计  /  '+name+'     '+period+'     更新于 '+result['updated'].replace('T',' ')+'     版本 '+result['version']+' · '+str(result['revision'])
            for n,(text,style,height) in enumerate([(line1,heading,29),('  ·  '.join(summary),small,min(400,28+16*(sum(map(len,summary))//90))),(note,small,32)]):
                sheet.set_row(n,height)
                sheet.merge_range(n,0,n,len(cols)-1,text,style)
            sheet.set_row(3,26)
            sheet.write_row(3,0,cols,labels)
            sheet.freeze_panes(4,4)
            line=4
            def write_row(values,record,band):
                nonlocal line
                sheet.set_row(line,21)
                sheet.write_row(line,0,values,cells[band,'text'])
                for j,key in enumerate(metrics):
                    value=record[key]
                    style='money' if key in ('spent','income') else 'roas' if key=='roas' else 'number'
                    if value is None:
                        value='不适用' if key=='violations' else '—' if key=='roas' else '待核实'
                        style='text'
                    sheet.write(line,base+j,value,cells[band,style])
                line+=1
            for n,row in enumerate(rows):
                values=[period,str(row['id']) if title!='运营组' else '',row['name'],row['team'],row['word']]
                if detail:
                    for cat in cats:
                        write_row(values+[cat],row['details'][cat],n%2)
                else:
                    write_row(values,row,n%2)
            if rows:
                sheet.autofilter(3,0,line-1,len(cols)-1)
            if not detail:
                write_row([period,'','全表合计','',''],result['total'],2)
    return output.getvalue()
