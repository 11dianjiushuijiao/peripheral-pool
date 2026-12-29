from pathlib import Path
import sys, re, json, collections
base=Path(__file__).resolve().parent / Path('farm/fpga/vivado_out/target_nanhu-g_proto_nm37_vu37p')
prefix='post_route' if '--baseline' in sys.argv else 'post_route_opt'
def read(name):
    return (base/'impl_rpt'/f'{prefix}_{name}.rpt').read_text(errors='replace')
def field(p,t):
    return int(re.search(p,t).group(1))
def evaluate():
    t=read('timing').split('WNS(ns)',1)[1].splitlines()[2].split()
    if len(t)!=12: raise RuntimeError('timing report incomplete')
    result=dict(zip('WNS TNS setup_failed setup_total WHS THS hold_failed hold_total WPWS TPWS pulse_failed pulse_total'.split(),map(float,t)))
    r=read('status')
    for k,m in [('routable','routable nets'),('routed','fully routed nets'),('routing_errors','nets with routing errors')]:
        result[k]=field(r'# of '+m+r'\.+\s*:\s*(\d+)',r)
    drc=read('drc')
    entries=re.findall(r'^\|\s*[^|]+\|\s*(Error|Critical Warning|Warning|Advisory|Info)\s*\|[^|]+\|\s*(\d+)\s*\|',drc,re.M|re.I)
    if sum(int(n) for k,n in entries)!=field(r'Violations found:\s*(\d+)',drc): raise RuntimeError('DRC report incomplete')
    result['drc_severe']=sum(int(n) for k,n in entries if k.lower() in ['error','critical warning'])
    result['drc_warning']=sum(int(n) for k,n in entries if k.lower()=='warning')
    skew=read('skew')
    result['skew_met']=skew.count('Slack (MET)')
    result['skew_failed']=skew.count('Slack (VIOLATED)')
    result['pass']=all(result[k]>=0 for k in ('WNS','WHS','WPWS')) and all(result[k]==0 for k in
        ('TNS','THS','TPWS','setup_failed','hold_failed','pulse_failed','drc_severe','routing_errors','skew_failed')) and result['routed']==result['routable']>0 and result['skew_met']>=48
    return result
if __name__=='__main__':
    result=evaluate()
    print(json.dumps(result,indent=2))
    if prefix.endswith('opt'):
        (base/'impl_rpt/post_route_opt_summary.json').write_text(json.dumps(result,indent=2)+'\n')
        if not result['pass']: sys.exit(2)
