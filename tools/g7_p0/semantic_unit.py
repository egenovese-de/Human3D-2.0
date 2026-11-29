"""Reproduce the independently executed simulator unit checks."""
from semantics import *
from pathlib import Path
from hashlib import sha1, sha256
import sys,json
oracle=Annotation('a'*64,('s',),'s',(.1,.1,.9,.9),'front',(Region('hand','left',(.2,.3,.4,.5),'visible','skin',1.),),'oracle_semantic')
tests={
 'deterministic': simulate(oracle,42)==simulate(oracle,42),
 'miss_forced': not simulate(oracle,42,miss=1,false_positive=0).observations,
 'laterality_forced': simulate(oracle,42,miss=0,flip=1,false_positive=0).observations[0].side=='right',
 'orientation_forced':simulate(oracle,42,orientation_error=1).orientation!='front',
 'visibility_forced':simulate(oracle,42,miss=0,visibility_error=1,false_positive=0).observations[0].visibility!='visible',
 'false_positive_forced':len(simulate(oracle,42,miss=0,false_positive=1).observations)==2,
 'ambiguous_abstention':not spatial_prompts(replace(oracle,ambiguous=True)),
 'no_geometry_claim':all(not p['optimizer_consumed'] and p['geometric_reliability'] is None for p in spatial_prompts(oracle)),
}
for seed in range(1000):
 a=simulate(oracle,seed); assert valid_box(a.subject_box); assert all(valid_box(r.box) for r in a.observations)
tests['1000_valid_seeded_outputs']=True
assert all(tests.values())
raw=Path(__file__).with_name('semantics.py').read_bytes()
blob=sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()
out={'scope':'semantic simulator unit controls; no photographic or reconstruction performance','python':sys.version,'source_sha256':sha256(raw).hexdigest(),'source_git_blob':blob,'tests':tests,'passed':sum(tests.values())}
Path(sys.argv[1]).write_text(json.dumps(out,indent=2)+'\n')
print(json.dumps(out,indent=2))
