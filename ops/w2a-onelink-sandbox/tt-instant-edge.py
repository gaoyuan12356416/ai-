"""Scoped response headers for the two immutable test URLs. Run in release ops."""
from pathlib import Path
import json
import re
import sys

sys.path.insert(0, '/mnt/data-disk/tt-resource-discovery/code/ops/tt-edgeone')
from cloud import call, ZONE

prefix = Path('prefix').read_text().strip()
assert re.fullmatch('/tt-discovery-assets/tt-fast/[0-9a-f]{16}/', prefix)
name = 'TT pilot context ' + prefix.split('/')[-2]
condition = ("$"+"{http.request.host} in ['ai.yingliangads.com'] and $"+
             "{http.request.uri.path} in ['"+prefix+"10P8.html', '"+prefix+"O2S9.html']")
headers = [
    {'Name':'Server-Timing', 'Action':'set', 'Value':'ttviewer;desc="$'+'{http.request.ip}"'},
    {'Name':'Cache-Control', 'Action':'set', 'Value':'private, no-store'},
]
rule = {'RuleName':name, 'Status':'enable', 'Branches':[{
    'Condition':condition,
    'Actions':[{'Name':'ModifyResponseHeader', 'ModifyResponseHeaderParameters':{'HeaderActions':headers}}]
}]}

def snapshot():
    result = call('DescribeL7AccRules', {'ZoneId':ZONE})
    assert len(result['Rules']) == result['TotalCount']
    return result['Rules']

def save(file, data):
    with Path(file).open('x', encoding='utf8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)

def without_priority(items):
    return [{k:v for k,v in r.items() if k!='RulePriority'} for r in items]

def own(current, before):
    matching = [r for r in current if r['RuleName']==name]
    assert len(matching)==1
    r = matching[0]
    assert all(t['RuleId']!=r['RuleId'] for t in before)
    assert len(r['Branches'])==1 and r['Branches'][0]['Condition']==condition
    return r

action = sys.argv[1]
backup = Path('edge-before.json')
if action=='apply':
    before=snapshot()
    assert all(r['RuleName']!=name and prefix not in json.dumps(r) for r in before)
    assert not backup.exists()
    save(backup,before)
    save('edge-request.json',rule)
    response=call('CreateL7AccRules',{'ZoneId':ZONE,'Rules':[rule]})
    save('edge-create.json',response)
    print('Submitted only the two pilot HTML paths')
else:
    before=json.loads(backup.read_text())
if action in ('apply','verify'):
    current=snapshot()
    item=own(current,before)
    assert without_priority([r for r in current if r['RuleName']!=name])==without_priority(before)
    assert item['Status']=='enable' and item['Branches']==rule['Branches']
    print('Confirmed exact test rule and',len(before),'unchanged existing rules')
elif action=='rollback':
    current=snapshot()
    item=own(current,before)
    assert item['Branches']==rule['Branches']
    call('DeleteL7AccRules',{'ZoneId':ZONE,'RuleIds':[item['RuleId']]})
    assert without_priority(snapshot())==without_priority([r for r in current if r['RuleName']!=name])
    print('Only this pilot response rule was removed')
else:
    raise SystemExit('Use apply, verify or rollback')
