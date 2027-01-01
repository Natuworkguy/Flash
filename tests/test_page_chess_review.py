"""Shared chess flashback dialog navigates without changing the live game."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

NODE = shutil.which("node")
PAGE = Path(__file__).parent.parent / "flash" / "web" / "index.html"


@unittest.skipUnless(NODE, "needs Node")
class ChessReviewDialogTests(unittest.TestCase):
    def test_review_can_show_actual_and_alternative_positions(self):
        page = PAGE.read_text(encoding="utf-8")
        start = page.index("function chessReview(")
        code = page[start:page.index("\n}\n", start) + 3]
        script = """
(async () => {
const nodes = new Map(), dialog = {
  open:false, querySelector(selector) {
    if (!nodes.has(selector)) nodes.set(selector, {
      _chess:{},setAttribute(){},hidden:false,disabled:false,textContent:""
    });
    return nodes.get(selector);
  },
  showModal(){this.open=true}, close(){this.open=false;this.onclose?.()},
  addEventListener(_,fn){this.onclose=fn}, remove(){this.removed=true}
};
const el=()=>dialog,
  document={body:{appendChild(){}},querySelector(){return null}};
const icon=x=>x; let chessDictation=null;
const chessCancelDictation=()=>{}, chessSquares=()=>{},
  chessPlace=(preview,fen)=>preview._chess.fen=fen,
  chessMarks=()=>{}, chessSq=x=>x;
const requests=[], fixture={before:"before",after:"after",
  better_fen:"alt",uci:"a2a4",
  better_uci:"e2e4",better:"e4",played:"a4",number:1,turn:"w",
  title:"Material",text:"text",method:"local"};
const command=async(name,id,chat,args)=>{
  requests.push({name,id,chat,args});
  return {...fixture,ply:args.ply,count:2};
};
const card={_chess:{flip:false,chat:"abc",game:{
  id:"g",fen:"live",moves:[{by:"user"},{by:"flash"}]
}}};
/* PRODUCTION_FIXTURE */
chessReview(card); await Promise.resolve(); await Promise.resolve();
const before=dialog.querySelector(".chess")._chess.fen;
dialog.querySelector(".review-played").onclick();
const after=dialog.querySelector(".chess")._chess.fen;
dialog.querySelector(".review-better").onclick();
const better=dialog.querySelector(".chess")._chess.fen;
dialog.querySelector(".review-next").onclick();
await Promise.resolve(); await Promise.resolve();
dialog.querySelector(".review-close").onclick();
console.log(JSON.stringify({before,after,better,
  live:card._chess.game.fen,requests,closed:dialog.removed}));
})();
"""
        out = subprocess.run(
            [NODE, "-"],
            input=script.replace("/* PRODUCTION_FIXTURE */", code),
            capture_output=True, text=True, check=True, timeout=15)
        got = json.loads(out.stdout)
        self.assertEqual(
            (got["before"], got["after"], got["better"], got["live"]),
            ("before", "after", "alt", "live"))
        self.assertEqual([x["args"]["ply"] for x in got["requests"]], [0, 1])
        self.assertTrue(all(x["name"] == "chess-review"
                            for x in got["requests"]))
        self.assertTrue(got["closed"])
