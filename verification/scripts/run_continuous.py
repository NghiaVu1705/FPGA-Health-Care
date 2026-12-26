#!/usr/bin/env python3
"""Small explicit demo campaign; independent of the full41-group signoff.

No report reuse. Every selected suite executes in fresh suite/seed directories;
all unselected/unimplemented mandatory suites remain NOT_RUN. Native commands
are serialized by the shared execution scheduler. --plan never runs a DUT.
"""
import argparse,copy,hashlib,json,re,sys,zipfile
from pathlib import Path
from evidence import EvidenceError,nonempty,sha256,source_snapshot,write_json,junit
from run_signoff import execute_roster,aggregate,tool_inventory
ROOT=Path(__file__).resolve().parents[2]
REGISTRY=Path(__file__).with_name('continuous_registry.json')
def validate_registry(data):
 if data.get('schema_version')!=1 or data.get('scope')!='CONTINUOUS_DEMO_SIMULATION_ONLY':raise EvidenceError('missing explicit demo-only profile')
 suites=data.get('suites',{})
 if not suites:raise EvidenceError('empty demo roster')
 for sid,s in suites.items():
  if not re.fullmatch(r'[a-zA-Z0-9_-]+',sid) or not s.get('scope'):raise EvidenceError('invalid suite identity/scope')
  if not isinstance(s.get('implemented'),bool):raise EvidenceError('missing implementation status')
  if not s['implemented']:
   if not s.get('remaining'):raise EvidenceError('unimplemented suite needs precise gap')
   continue
  if not s.get('argv') or s.get('timeout',0)<=0:raise EvidenceError('missing command/bounded timeout')
  seeds=s.get('seeds',[])
  if not seeds or len(set(seeds))!=len(seeds) or any(type(x)!=int or x<1 for x in seeds):raise EvidenceError('invalid seeds')
  if not s.get('evidence'):raise EvidenceError('missing mandatory evidence')
  for e in s['evidence']:
   if e.get('kind')!='junit' or not e.get('expected') or len(set(e['expected']))!=len(e['expected']):raise EvidenceError('require explicit nonempty JUnit testcase identities')
 return suites

def validate_exact_roster(result,suite):
 for run in result['runs']:
  if run['status']!='PASS':continue
  try:
   for a,e in zip(run['artifacts'],suite['evidence']):
    observed=junit(a['path'],e['expected'])
    if observed['sha256']!=a['sha256'] or observed['testcases']!=len(e['expected']):raise EvidenceError('stale or unexpected testcase roster')
    matches=[sum(n==x or n.endswith('::'+x) for n in observed['names']) for x in e['expected']]
    if any(v!=1 for v in matches):raise EvidenceError('ambiguous testcase identity')
   run['exact_roster_status']='PASS'
  except (EvidenceError,OSError,ValueError) as exc:run.update(status='FAIL',exact_roster_status='FAIL',reason=str(exc))
  write_json(Path(run['log']).parent/'exact_roster.json',{'status':run['status'],'reason':run.get('reason','all exact testcase identities present'),'artifacts':run['artifacts']})
 result['status']=aggregate(r['status'] for r in result['runs'])
 return result

def campaign(registry,out,profile,root=ROOT,only=(),jobs=2,expected_hash=None):
 root=Path(root).resolve();out=Path(out).resolve();suites=validate_registry(registry)
 selected=list(only) if only else list(suites)
 if len(set(selected))!=len(selected) or set(selected)-set(suites):raise EvidenceError('unknown/duplicate selected suite')
 before=source_snapshot(root)
 profile_before=sha256(nonempty(profile))
 if expected_hash and before['sha256']!=expected_hash:raise EvidenceError('source differs from coordinated freeze')
 for sid in selected:
  for p,h in suites[sid].get('source_sha256',{}).items():
   if sha256(root/p)!=h:raise EvidenceError('sealed suite input changed: '+p)
 out.mkdir(parents=True,exist_ok=False)
 write_json(out/'registry.json',registry);write_json(out/'source_before.json',before)
 with zipfile.ZipFile(out/'source_snapshot.zip','w',zipfile.ZIP_DEFLATED) as archive:
  for p in before['files']:archive.write(root/p,p)
 with zipfile.ZipFile(out/'source_snapshot.zip') as archive:
  if {p:hashlib.sha256(archive.read(p)).hexdigest() for p in archive.namelist()}!=before['files']:
   raise EvidenceError('source changed during archive creation')
 tools=tool_inventory()
 executable=[sid for sid in selected if suites[sid]['implemented']]
 results={sid:{'status':'NOT_RUN','scope':s['scope'],'reason':s.get('remaining','not selected in development subset'),'runs':[]} for sid,s in suites.items()}
 # No fail-fast omission: every selected executable suite gets a result.
 partial=execute_roster(executable,suites,out,profile,before,root,jobs)
 for sid,result in partial.items():results[sid]=validate_exact_roster(result,suites[sid])
 after=source_snapshot(root);changed=[p for p in set(before['files'])|set(after['files']) if before['files'].get(p)!=after['files'].get(p)]
 if sha256(profile)!=profile_before:changed.append(str(profile))
 status='FAIL' if changed else aggregate(s['status'] for s in results.values())
 report={'scope':registry['scope'],'status':status,'full_L1_signoff':'NOT_RUN','board_demonstration':'BLOCKED','board_reason':'Target Tang Mega138K Pro Dock+ESP32S3; actual physical unit/programming/HIL unverified.','mandatory_formal_remaining':['P-SCH-01','P-SCH-02','P-LIVE-01'],'suites':results,'source_before':before,'source_after':after,'changed_sources':sorted(changed),'registry_sha256':sha256(out/'registry.json'),'archive_sha256':sha256(out/'source_snapshot.zip'),'profile':str(profile),'profile_sha256':sha256(profile),'selected':selected,'jobs':jobs,'no_reuse':True}
 report.update(tools=tools,profile_sha256_before=profile_before)
 write_json(out/'manifest.json',report);return report

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--registry',type=Path,default=REGISTRY);p.add_argument('--profile',type=Path,default=Path(__file__).with_name('continuous_profile.json'));p.add_argument('--out',type=Path,required=True);p.add_argument('--only',nargs='*');p.add_argument('--jobs',type=int,choices=[1,2,3],default=2);p.add_argument('--plan',action='store_true');p.add_argument('--expected-source-hash');a=p.parse_args();r=json.loads(nonempty(a.registry).read_text());suites=validate_registry(r);nonempty(a.profile)
 if a.plan:
  a.out.mkdir(parents=True,exist_ok=False);write_json(a.out/'plan.json',{'status':'NOT_RUN','registry':r,'profile':json.loads(a.profile.read_text()),'source':source_snapshot(ROOT),'tools':tool_inventory(),'invocation_after_coordinated_freeze':'run_continuous.py --out <fresh> --expected-source-hash <freeze-sha> --jobs 2'});print('NOT_RUN plan prepared');return 0
 result=campaign(r,a.out,a.profile,only=a.only or (),jobs=a.jobs,expected_hash=a.expected_source_hash);print(result['status'],a.out/'manifest.json');return int(result['status']!='PASS')
if __name__=='__main__':
 try:raise SystemExit(main())
 except (EvidenceError,OSError,ValueError) as e:print('FAIL:',e);raise SystemExit(1)
