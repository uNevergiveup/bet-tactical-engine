import unittest
from datetime import datetime, timedelta, timezone

import prematch_console as pc

TZ = timezone(timedelta(hours=1))


def _b(hour, state="SIN_PREPARAR"):
    s = datetime(2026, 12, 17, hour, tzinfo=TZ)
    return {"from_madrid": s.isoformat(), "to_madrid": (s + timedelta(hours=2)).isoformat(), "state": state}


class HiddenBatches(unittest.TestCase):
    def test_hidden_rules(self):
        bs = [_b(15), _b(16, "PREPARADO"), _b(17), _b(18), _b(19), _b(20, "RESEARCH"), _b(21), _b(22)]
        pc._mark_hidden(bs, datetime(2026, 12, 17, 17, 30, tzinfo=TZ))
        got = {datetime.fromisoformat(b["from_madrid"]).hour: b["hidden_reason"] for b in bs}
        self.assertEqual(got, {15: "HORA_PASADA", 16: None, 17: "CUBIERTO_POR_LOTE", 18: None,
                               19: None, 20: None, 21: "CUBIERTO_POR_LOTE", 22: None})


if __name__ == "__main__":
    unittest.main()
