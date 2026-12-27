import asyncio
import ast
import importlib.util
import json
import os
import signal
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT=Path(__file__).resolve().parents[1]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
m=load('evidence_test',ROOT/'ai_evidence.py')
c=load('ett_calc_test',ROOT/'algorithm/ett/calc.py')


def fixture():
    return {'facts':{'note_count':100,'ln_count':30,'original_duration_seconds':120},'pipeline':{
        'parsedSummary':{'columnCount':4,'metadata':{'BeatmapID':'5774801','Title':'T','Version':'4K'}},
        'patternReport':{'Category':'RC','ModeTag':'RC','LNPercent':.3,'Duration':120000,'Clusters':[{'Pattern':'Stream','BPM':180,'Amount':10}]},
        'ettResult':{'etternaVersion':'0.72.3','values':dict.fromkeys(m._SKILLS,20.5)},
        'actualEstimatorAlgorithm':'Azusa','rework':{'star':6.2,'numericDifficulty':12,'estDiff':'Test'}}}

class ContractTests(unittest.TestCase):
    def test_mods_are_explicit(self):
        for mods,expected in [('',1),('NM',1),('+dt',1.5),('HT',.75)]:
            self.assertEqual(m._normalize_request(5774801,mods)[2],expected)
        for mods in ['HR','HDDT','IN','HO','4K','NC','DT1.2']:
            with self.assertRaises(NotImplementedError): m._normalize_request(5774801,mods)
        for bid in [0,-1,True,'5774801',2.5]:
            with self.assertRaises(ValueError): m._normalize_request(bid,'NM')

    def test_rate_and_raw_pattern_units_are_separate(self):
        r=m._normalize_pipeline(fixture(),5774801,'DT',1.5,'now')
        self.assertEqual(r['facts']['effective_duration_seconds'],80)
        self.assertEqual(r['pattern']['rate'],1)
        self.assertEqual(r['pattern']['data']['Clusters'][0]['BPM'],180)
        self.assertEqual(r['pattern']['data']['LNPercent'],.3)
        self.assertEqual(r['difficulty']['rate'],1.5)
        self.assertEqual(r['difficulty']['version_actual'],'0.72.3')
        self.assertEqual(r['difficulty']['score_goal'],.93)
        self.assertEqual(r['estimator']['kind'],'community_estimate')

    def test_version_fallback_is_not_hidden(self):
        f=fixture(); f['pipeline']['ettResult']['etternaVersion']='0.75.0'
        f['pipeline']['ettResult']['etternaVersionFallbackReason']='old unsupported'
        r=m._normalize_pipeline(f,5774801,'NM',1,'now')
        self.assertEqual(r['difficulty']['version_actual'],'0.75.0')
        self.assertTrue(any('0.75.0' in s for s in r['limitations']))

    def test_partial_does_not_invent_missing_zero(self):
        f=fixture(); f['pipeline']['ettResult']=None; f['pipeline']['ettError']='7K assertion'
        r=m._normalize_pipeline(f,5774801,'NM',1,'now')
        self.assertEqual(r['status'],'partial')
        self.assertIsNone(r['difficulty']['values'])
        self.assertEqual(r['difficulty']['error'],'7K assertion')

    def test_unfinished_mixed_labels_are_withheld(self):
        f=fixture(); f['pipeline']['actualEstimatorAlgorithm']='Companella'
        r=m._normalize_pipeline(f,5774801,'NM',1,'now')
        self.assertIsNone(r['estimator']['label'])
        self.assertIsNone(r['estimator']['numeric_difficulty'])
        self.assertEqual(r['estimator']['star_calculator'],'Sunny')
        self.assertEqual(r['estimator']['label_status'],'unavailable')

    def test_pattern_subtype_ratios_stay_structured(self):
        f=fixture(); f['pipeline']['patternReport']['Clusters'][0]['SpecificTypes']=[['Jumpstream',.75]]
        r=m._normalize_pipeline(f,5774801,'NM',1,'now')
        self.assertEqual(r['pattern']['data']['Clusters'][0]['SpecificTypes'],[['Jumpstream',.75]])

    def test_nonfinite_calculation_rejected(self):
        f=fixture(); f['pipeline']['ettResult']['values']['Overall']=float('nan')
        r=m._normalize_pipeline(f,5774801,'NM',1,'now')
        self.assertEqual(r['difficulty']['status'],'unavailable')
        json.dumps(r,allow_nan=False)
        for invalid in ['nan','inf','-1']:
            with self.assertRaises(c.OfficialRunnerError): c._parse_runner_stdout(f'{invalid} 2 3 4 5 6 7 8')

    def test_bid_mismatch_is_rejected(self):
        with self.assertRaises(ValueError): m._normalize_pipeline(fixture(),123,'NM',1,'now')

    def test_7k_assertion_attempts_original_exactly_once(self):
        chart=types.SimpleNamespace(columns=[0,3,6],note_starts=[0,100,200])
        failure=c.OfficialRunnerError(c.ROW_COUNT_ASSERT_SIGNATURE)
        with patch.object(c,'_resolve_official_runner_path',return_value=Path('/fake')), patch.object(c,'_run_runner',side_effect=failure) as run:
            with self.assertRaisesRegex(c.OfficialRunnerError,'未删中轨或转成 6K'):
                c._compute_difficulties_uncached(chart,keycount=7)
            self.assertEqual(run.call_count,1)
            payload=run.call_args.args[1].splitlines()
            self.assertTrue(payload[0].startswith('7 '))
            self.assertEqual(payload[2],'8 0.100000')
            self.assertEqual(payload[3],'64 0.200000')

    def test_4_6_7k_success_entry_points_keep_original_lanes(self):
        for keys in [4,6,7]:
            chart=types.SimpleNamespace(columns=[0,keys-1],note_starts=[0,100])
            with patch.object(c,'_resolve_official_runner_path',return_value=Path('/fake')), patch.object(c,'_run_runner',return_value='1 2 3 4 5 6 7 8') as run:
                self.assertEqual(c._compute_difficulties_uncached(chart,keycount=keys)['Overall'],1)
                self.assertTrue(run.call_args.args[1].startswith(f'{keys} '))
                self.assertIn(f'{1<<(keys-1)} 0.100000',run.call_args.args[1])

class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_coalescing_and_cache_are_copy_safe(self):
        s=m._EvidenceService()
        async def compute(*args):
            await asyncio.sleep(.02)
            return {'schema':m.SCHEMA,'status':'ok','chart':{'bid':1}}
        with patch.object(m,'_run_worker',side_effect=compute) as run:
            a,b=await asyncio.gather(s.analyze(1,'NM'),s.analyze(1,'NM'))
            self.assertEqual(run.call_count,1)
            a['chart']['bid']=99
            cached=await s.analyze(1,'NM')
            self.assertEqual(cached['chart']['bid'],1)
            self.assertTrue(cached['cached'])
            self.assertEqual(run.call_count,1)
        await s.close()

    async def test_one_waiter_cancel_does_not_cancel_other(self):
        s=m._EvidenceService(); gate=asyncio.Event()
        async def compute(*args):
            await gate.wait(); return {'status':'ok'}
        with patch.object(m,'_run_worker',side_effect=compute):
            a=asyncio.create_task(s.analyze(1,'NM')); b=asyncio.create_task(s.analyze(1,'NM'))
            await asyncio.sleep(.01); a.cancel()
            with self.assertRaises(asyncio.CancelledError): await a
            self.assertFalse(s.inflight[(1,'NM')].cancelled())
            gate.set(); self.assertEqual((await b)['status'],'ok')
        await s.close()

    async def test_last_waiter_cancel_finishes_worker_cleanup(self):
        s=m._EvidenceService(); cleaned=asyncio.Event()
        async def compute(*args):
            try: await asyncio.sleep(99)
            finally: cleaned.set()
        with patch.object(m,'_run_worker',side_effect=compute):
            a=asyncio.create_task(s.analyze(1,'NM')); await asyncio.sleep(.01); a.cancel()
            with self.assertRaises(asyncio.CancelledError): await a
            self.assertTrue(cleaned.is_set()); self.assertFalse(s.inflight)

    async def test_timeout_is_unavailable_and_not_cached(self):
        s=m._EvidenceService()
        with patch.object(m,'TIMEOUT_SECONDS',.01), patch.object(m,'_run_worker',side_effect=lambda *a: asyncio.sleep(99)):
            # AsyncMock needs a coroutine body, not a returned unawaited coroutine.
            async def slow(*a): await asyncio.sleep(99)
            with patch.object(m,'_run_worker',side_effect=slow): r=await s.analyze(1,'NM')
        self.assertEqual(r['status'],'unavailable'); self.assertFalse(s.cache)

    async def test_terminate_cleans_real_process_group(self):
        proc=await asyncio.create_subprocess_exec(sys.executable,'-c','import time; time.sleep(99)',start_new_session=True)
        await m._stop_process_group(proc)
        self.assertIsNotNone(proc.returncode)
        with self.assertRaises(ProcessLookupError): os.kill(proc.pid,0)

    async def test_terminate_cleans_detached_browser_style_child(self):
        script='import subprocess,sys,time; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(99)"], start_new_session=True); print(p.pid,flush=True); time.sleep(99)'
        proc=await asyncio.create_subprocess_exec(sys.executable,'-c',script,start_new_session=True,stdout=asyncio.subprocess.PIPE)
        child=int(await proc.stdout.readline())
        self.assertIn(child,m._child_processes(proc.pid))
        await m._stop_process_group(proc)
        path=Path(f'/proc/{child}/stat')
        for _ in range(30):
            if not path.exists() or path.read_text().rsplit(')',1)[1].split()[0]=='Z': break
            await asyncio.sleep(.01)
        self.assertTrue(not path.exists() or path.read_text().rsplit(')',1)[1].split()[0]=='Z')

    async def test_cancelled_worker_removes_parent_owned_temp_files(self):
        original=asyncio.create_subprocess_exec
        seen={}
        async def child(*args,**kwargs):
            seen['directory']=kwargs['env']['MANIA_EVIDENCE_WORKDIR']
            proc=await original(sys.executable,'-c',
                'import os,pathlib,time; pathlib.Path(os.environ["MANIA_EVIDENCE_WORKDIR"],"chart.osu").write_text("x"); time.sleep(99)',**kwargs)
            seen['proc']=proc
            return proc
        with patch.object(m.asyncio,'create_subprocess_exec',side_effect=child):
            task=asyncio.create_task(m._run_worker(1,'NM'))
            while 'proc' not in seen: await asyncio.sleep(.001)
            await asyncio.sleep(.02)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        self.assertIsNotNone(seen['proc'].returncode)
        self.assertFalse(Path(seen['directory']).exists())

    async def test_existing_ett_handler_reports_original_chart_failure(self):
        # Consumer source is read from the unchanged deployed-source mirror.
        path=ROOT/'handlers/ett.py'
        if not path.exists():
            path=ROOT.parents[2]/'osu-plugin-repair/source/astrbot_plugin_osumania_toolkit/handlers/ett.py'
        tree=ast.parse(path.read_text())
        function=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='run_ett')
        message='MinaCalc 0.75.1 无法计算该 7K 原谱（手部音符计数断言失败）。已保留全部轨道，未删中轨或转成 6K，不提供近似 MSD。'
        ns={'AstrMessageEvent':object,'parse_cmd':lambda x:(1,None,None,None,'NM',[]),
            'get_attached_file':AsyncMock(side_effect=c.OfficialRunnerError(message)),
            '_CHART_EXTS':('.osu',),'OfficialRunnerError':c.OfficialRunnerError,
            'ETTParseError':type('ETTParseError',(Exception,),{}),
            'ETTNotManiaError':type('ETTNotManiaError',(Exception,),{}),
            'ETTUnsupportedKeyError':type('ETTUnsupportedKeyError',(Exception,),{}),
            'Path':Path,'asyncio':asyncio}
        exec(compile(ast.Module(body=[function],type_ignores=[]),str(path),'exec'),ns)
        event=types.SimpleNamespace(message_str='/ett 5774801',plain_result=lambda s:s)
        result=[x async for x in ns['run_ett'](object(),event)]
        self.assertEqual(result,['计算失败：'+message])

if __name__=='__main__': unittest.main()
