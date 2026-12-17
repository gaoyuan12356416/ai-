import unittest
from features.tt_assignment.selection import choose


def ch(asset,lang,cents,branches):
    return dict(asset_id=asset, bc_id="70"+asset, language=lang, cents=cents, branches=branches)


class TTSelection(unittest.TestCase):
    def test_fallback_order_and_ties(self):
        cs=[ch("1","en",100,{"female":{"revenge":6000}}),ch("2","en",8,{"male":{"ceo":9000}}),
            ch("3","en",0,{}),ch("4","en",1,{}),ch("5","de",1000,{"female":{"revenge":10000}})]
        facts={"hit":["en","female",["revenge"]],"miss":["en","male",["other"]],"fr":["fr","male",["ceo"]]}
        rows,stages=choose(["hit","miss","miss","fr"],facts,cs)
        self.assertEqual(stages,["profile","empty_profile","empty_profile","no_language"])
        self.assertEqual(rows[0]["asset_id"],"1")
        self.assertEqual({r["asset_id"] for r in rows[1:3]},{"3","4"})
        self.assertEqual([r["bc_id"] for r in rows],["70"+r["asset_id"] for r in rows[:3]]+[None])
        self.assertIsNone(rows[-1]["asset_id"])
        rows, stages=choose(["miss","miss"],facts,cs[:2])
        self.assertEqual([r["asset_id"] for r in rows],["2","2"])
        self.assertEqual(stages,["lowest_income"]*2)

    def test_highest_sum_and_missing_classification(self):
        cs=[ch("1","en",5,{"male":{"a":6000,"b":0}}),ch("2","en",20,{"male":{"a":3500,"b":3200}})]
        rows, stages=choose(["a","b","c"],{"a":["en","male",["b","a","a"]],"b":["en","",[]],
                                          "c":["","male",["a"]]},cs)
        self.assertEqual([r["asset_id"] for r in rows],["2","1",None])
        self.assertEqual(stages,["profile","lowest_income","no_language"])
