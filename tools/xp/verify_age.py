"""Fixture experiment: execute the three actual methods on identical injected evidence.

No real photos or PIFuHD/normal inference; the Blender modifier itself is real.
Publish inspectable fixture OBJ, original arrays, metadata and ablations.
"""
import argparse
import json
from pathlib import Path
import sys
from threading import Event,Thread
from time import perf_counter
from unittest.mock import patch

import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tests"))

from test_supermesh_desktop import Provider,views,normals
from test_age import torso_fixture
from human3d.session import Session
from human3d.reconstruction import write_json
from human3d.process_resources import ProcessTreeSampler
from human3d.xp.age import scaffold,solve,cage_mesh
from human3d.xp.age_replay import replay,measure,rms
from human3d.xp.highpoly import HighPolyService
from human3d.xp.highpoly_settings import HighPolySettings
from human3d.xp.highpoly_mesh import mapped_mesh,write_obj
from human3d.xp.highpoly_photo import rasterize
from human3d.xp.postxp_application import CUT_REPLACE,BLENDER_SHRINKWRAP,ANATOMICAL_GUIDANCE,PostXPConfiguration
from human3d.xp.postxp_supermesh import PostXPService
from human3d.xp.service import verified


def measured(action):
    sampler=ProcessTreeSampler()
    stop=Event()
    def sample():
        while not stop.is_set():
            sampler.sample()
            stop.wait(.05)
    thread=Thread(target=sample,daemon=True)
    started=perf_counter()
    thread.start()
    try:
        result=action()
    finally:
        stop.set()
        thread.join()
    return result,perf_counter()-started,sampler.peak


def compare_chart(v,f,chart,size,cancel,cache_dir):
    d=chart.metadata["diagnostics"]
    with mapped_mesh(chart) as (cv,cf):
        observed=rasterize(cv,cf,size,cancel)
    with np.load(cache_dir/d["evidence_cache"],allow_pickle=False) as cache:
        absolute=cache["absolute"]
    observed[~absolute]=np.nan
    native=rasterize(v,f,size,cancel)
    known=np.isfinite(observed)
    overlap=known&np.isfinite(native)
    residual=native[overlap]-observed[overlap]
    # Compare depth at exactly the same chart pixels, not nearest surface
    # distance to a partially observed body.
    return dict(observed_pixels=int(known.sum()),overlap_pixels=int(overlap.sum()),
                coverage=float(overlap.sum()/known.sum()) if known.any() else None,
                depth_rms=float(np.sqrt(np.mean(residual**2))) if len(residual) else None)


def run(output):
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    cancel=Event()
    session=Session(output/"fixture-project",create=True)
    primary=output/"fixture-front.png"
    Image.new("RGB",(80,80),"#828282").save(primary)
    session.ingest([str(primary)])
    target=session.store.load().photos.photos[0]
    provider=Provider()
    highpoly=HighPolyService(session.store.directory,provider,"age-fixture",HighPolySettings(grid=128))
    report=dict(dataset="existing synthetic CPU shell fixture; injected pose and normal data, no real photography",
                methods={},units="normalized XP; native initialization is not ground truth")
    raw_id=None;chart_key=None;age_result=None
    with (patch("human3d.xp.postxp_supermesh.view_evidence",side_effect=views),
          patch("human3d.xp.postxp_supermesh.normal_evidence",side_effect=normals)):
        for name in (CUT_REPLACE,BLENDER_SHRINKWRAP,ANATOMICAL_GUIDANCE):
            config=PostXPConfiguration(resolution=32,surface_application_method=name)
            result,duration,peak=measured(lambda:PostXPService(highpoly,config).generate(target,cancel,lambda _:None))
            details=result.metadata["diagnostics"]
            assert details["surface_application_method"]==name
            assert details["replacement_sources"],f"{name}: no actual observations"
            lookup={r.id:r for r in highpoly.results()}
            raw=lookup[details["reference_result"]]
            source=details["replacement_sources"][0]
            key=source["evidence_cache"]
            chart=next(r for r in lookup.values() if r.metadata["diagnostics"].get("evidence_cache")==key and
                       r.metadata["diagnostics"].get("region")=="Target visible surface" and
                       r.metadata["diagnostics"].get("processing_stage") in ("Registered surface","Independent photographic surface"))
            if raw_id is None:
                raw_id,chart_key=raw.id,key
                with mapped_mesh(raw) as (v,f):
                    write_obj(output/"raw.obj",v,f)
                with mapped_mesh(chart) as (v,f):
                    write_obj(output/"common-observed-chart.obj",v,f)
            assert raw.id==raw_id and key==chart_key
            with mapped_mesh(result) as (v,f),mapped_mesh(raw) as (rv,rf):
                write_obj(output/(name+".obj"),v,f)
                geometry=measure(v,f,cancel,intersections=True)
                agreement=compare_chart(v,f,chart,config.resolution,cancel,highpoly.directory/"postxp-cache")
                displacement=rms(v-rv) if v.shape==rv.shape and np.array_equal(f,rf) else None
                if name==ANATOMICAL_GUIDANCE:
                    np.testing.assert_array_equal(f,rf)
                    assert not np.array_equal(v,rv)
                    age_result=result
            report["methods"][name]=dict(result=result.id,raw=raw.id,common_chart_cache=key,
                                         elapsed_seconds=duration,sampled_peak_process_tree_bytes=peak,
                                         initialization_displacement_rms=displacement,**geometry,
                                         observed_chart_agreement=agreement)
            if name==ANATOMICAL_GUIDANCE:
                report["methods"][name]["age_statistics"]=details["age_statistics"]
            write_json(output/"report.json",report)
    assert provider.calls==1
    report["raw_provider_calls"]=provider.calls
    report["age_replay"]=replay(session.store.directory,age_result.id,output/"shared-evidence-ablation",cancel,
                               intersections=True,progress=lambda _:None,compare_structural=True)["cases"]
    # The structural-only ablation uses the exact same saved raw and
    # photographic evidence as the desktop method, including chart pixels.
    ablation=output/"shared-evidence-ablation"/"without-structural-reference"/"provenance.npz"
    with np.load(ablation,allow_pickle=False) as data, mapped_mesh(raw) as (rv,rf):
        control=rv+data["applied_displacement"]
        report["age_replay"]["without-structural-reference"]["observed_chart_agreement"]=compare_chart(
            control,rf,chart,config.resolution,cancel,highpoly.directory/"postxp-cache")
    # Independent connected asymmetric torso with known directional observations.
    v,f,j,labels,entries=torso_fixture()
    state=scaffold(v,f,j,labels,cancel)
    folder=output/"connected-torso-fixture";folder.mkdir()
    write_obj(folder/"raw.obj",v,f)
    c,cf=cage_mesh(state[0]);write_obj(folder/"initial-scaffold.obj",c,cf)
    torso={}
    base=None
    for name,norm,rel in (("full",True,True),("without-normals",False,True),("without-relations",True,False)):
        (points,data,stats),duration,peak=measured(lambda:solve(v,f,*state,entries,cancel,normal_term=norm,relations=rel))
        if base is None:base=points.copy()
        write_obj(folder/(name+".obj"),points,f)
        np.savez_compressed(folder/(name+".npz"),**data)
        cage,cf=cage_mesh(state[0],data["coefficients"]);write_obj(folder/(name+"-scaffold.obj"),cage,cf)
        torso[name]=dict(**stats,**measure(points,f,cancel),elapsed_seconds=duration,
                         sampled_peak_process_tree_bytes=peak,difference_from_full_rms=rms(points-base),
                         transverse_displacement_rms=rms((points-v)[:,:2]),
                         component_rms=np.sqrt(np.mean(data["anatomical_displacement_components"]**2,axis=0)).tolist())
    legacy_state=scaffold(v,f,j,labels,cancel,adaptive=False)
    (legacy,legacy_data,legacy_stats),duration,peak=measured(lambda:solve(v,f,*legacy_state,entries,cancel))
    write_obj(folder/"legacy-v2.obj",legacy,f)
    c,cf=cage_mesh(legacy_state[0]);write_obj(folder/"legacy-v2-scaffold.obj",c,cf)
    torso["legacy-v2"]=dict(**legacy_stats,**measure(legacy,f,cancel,intersections=True),
                            elapsed_seconds=duration,sampled_peak_process_tree_bytes=peak,
                            difference_from_full_rms=rms(legacy-base),
                            transverse_displacement_rms=rms((legacy-v)[:,:2]))
    torso["full"]["self_intersections"]=measure(base,f,cancel,intersections=True)["self_intersections"]
    from dataclasses import replace
    no_reference=[replace(s,reference_parts=()) for s in state[0]]
    (nr,nrdata,nrstats),duration,peak=measured(lambda:solve(v,f,no_reference,*state[1:],entries,cancel))
    write_obj(folder/"without-structural-reference.obj",nr,f)
    torso["without-structural-reference"]=dict(**nrstats,**measure(nr,f,cancel,intersections=True),
                        elapsed_seconds=duration,sampled_peak_process_tree_bytes=peak,
                        difference_from_full_rms=rms(nr-base),transverse_displacement_rms=rms((nr-v)[:,:2]))
    from human3d.xp.age_structural import structural_mesh
    for kind,part_kind in (("structural","bone"),("soft tissue","muscle")):
        ref=structural_mesh(state[0],part_kind)
        if ref is not None:
            (av,af),owners,_=ref
            write_obj(folder/("atlas-"+kind.replace(" ","-")+".obj"),av,af,
                      attribution="BodyParts3D, Copyright (c) The Database Center for Life Science; "
                      "CC BY-SA 2.1 Japan; clustered and subject-relative reference proxy. "
                      "https://creativecommons.org/licenses/by-sa/2.1/jp/")
            np.savez_compressed(folder/("atlas-"+kind.replace(" ","-")+".npz"),face_fma_id=owners)
    report["connected_torso_fixture"]=torso
    report["resource_note"]="Sampled total working set at 50 ms intervals, including observable subprocesses; not exact peak or isolated incremental allocation."
    write_json(output/"report.json",report)
    print("AGE_FIXTURE_REPORT "+json.dumps(report,separators=(",",":")))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",required=True,type=Path)
    run(parser.parse_args().output)
