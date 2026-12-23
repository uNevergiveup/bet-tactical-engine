import copy,json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import prematch_market_mapping_v1 as m
ROOT=Path(__file__).resolve().parents[1]/'outputs/reconciliation_real_20261111'
class ContractTests(unittest.TestCase):
 def signal(self,**kw):return dict(metric='goals',team_side='home',status='SUPPORTED_DESCRIPTIVE_SIGNAL',contradictions=[],**kw)
 def test_direct_team_ft_structural_match(self):self.assertEqual(m.classify_signal_market([self.signal()],'goals','home','FULL_TIME',{'line':1.5})[0],'SUPPORTED_MARKET_MATCH')
 def test_total_cannot_inherit_team_model(self):self.assertEqual(m.classify_signal_market([self.signal()],'goals',None,'FULL_TIME',{'line':2.5})[0],'DESCRIPTIVE_ONLY')
 def test_period_opposite_side_offside_and_contradiction(self):
  s=self.signal()
  self.assertEqual(m.classify_signal_market([s],'goals','home','FIRST_HALF',{'line':1.5})[0],'MARKET_WITHOUT_EVIDENCE')
  self.assertNotEqual(m.classify_signal_market([s],'goals','away','FULL_TIME',{'line':1.5})[0],'SUPPORTED_MARKET_MATCH')
  self.assertEqual(m.classify_signal_market([s],'offsides','home','FULL_TIME',{'line':1.5})[0],'DESCRIPTIVE_ONLY')
  s['contradictions']=['OPPOSITE_TRENDS'];self.assertEqual(m.classify_signal_market([s],'goals','home','FULL_TIME',{'line':1.5})[0],'CONTRADICTED')
 def test_integer_settlement_and_unbacked_not_promoted(self):
  s=self.signal();self.assertEqual(m.classify_signal_market([s],'goals','home','FULL_TIME',None)[0],'DATA_INSUFFICIENT')
  s['status']='INSUFFICIENT_DATA';self.assertEqual(m.classify_signal_market([s],'goals','home','FULL_TIME',{'line':1.5})[0],'DATA_INSUFFICIENT')
