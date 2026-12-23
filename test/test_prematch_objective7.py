"""Objective 7 regressions over frozen 12/11 artifacts; never use network."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bwin_discovery
import prematch_opportunity_scanner as scanner
import prematch_pattern_discovery as discovery
import prematch_prospective_trial as trial
import prematch_runtime as runtime
from prematch_tactical_signal_engine import load_expanded_statistical_dossiers


ROOT=Path(__file__).resolve().parents[1]
RECON=ROOT/'outputs/control/runs/python_engine_real_v1/bwin_reconciliation_objective5_1_v1/reconciliation_73.json'
BASE=ROOT/'outputs/discovery/2026-11-12_1500_0300/prospective_trial'
RUN=BASE/'daily_runs/20261112T175850794404'
UEFA={1528958,1528959,1528960,1528961,1528962,1528963,1528964,1545613}


class Objective7Tests(unittest.TestCase):


    def test_scanner_domain_blocks_exit_zero_technical_exception_exits_two(self):
        completed={'mode':'PREMATCH_SNAPSHOT_SCREEN','counts':{},
                   'audits':[{'fixture_id':1,'status':'BLOCKED','reasons':['SHORT_LEAD']}]}
        with patch.object(scanner,'produce',return_value=completed):
            self.assertEqual(scanner.main(['--preselection','x','--preflight','y','--output-dir','z']),0)
        with patch.object(scanner,'produce',side_effect=ValueError('broken')):
            self.assertEqual(scanner.main(['--preselection','x','--preflight','y','--output-dir','z']),2)

    def test_handoff_distinguishes_legitimate_no_bet_and_technical_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run=root/'run'
            domain=runtime.write_handoff(root,run,[],[{'phase':'coverage','reason':'INSUFFICIENT'}])
            self.assertEqual(domain['status'],'INSUFFICIENT_EVIDENCE')
            self.assertEqual(domain['run_outcome'],'NO_BET_LEGITIMATE')
            technical=runtime.write_handoff(root,root/'run2',[],[
                {'phase':'scanner','failure_class':'TECHNICAL','reason':'EXIT_2'}])
            self.assertEqual(technical['status'],'TECHNICAL_FAILURE')


if __name__=='__main__':unittest.main()
