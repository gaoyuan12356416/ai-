"""Run only after switching the public entries back to A. Keep the other EdgeOne rules unchanged."""
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tt-edgeone'))
from cloud import ZONE, call


def main(backup):
    cfg = Path('/etc/nginx/default.d')
    for name in ('tt-drama-search.conf','tt-drama-code-search.conf'):
        if (cfg/name).read_bytes() != (backup/name).read_bytes():
            raise RuntimeError('Restore the original page configurations first')
    before = json.loads((backup/'edge-html-before.json').read_text())
    if before['RuleName'] != 'TT production public HTML' or before['Status'] != 'enable':
        raise ValueError('Unexpected HTML rule')
    def get():
        rules = call('DescribeL7AccRules',{'ZoneId':ZONE})['Rules']
        live, = [r for r in rules if r['RuleId']==before['RuleId']]
        return {k:live[k] for k in before}
    actual = get()
    if actual == before:
        return
    if actual != dict(before, Status='disable'):
        raise RuntimeError('Edge rule drifted')
    call('ModifyL7AccRule',{'ZoneId':ZONE,'Rule':before})
    if get()!=before:
        raise RuntimeError('Check the HTML rule after propagation')
    print('Original public HTML cache rule restored')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
