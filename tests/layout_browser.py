"""Pixel-level regression with Chromium's real layout and a synthetic video clock.
Run python tests/layout_browser.py using Playwright with Chromium installed.
The transport is stubbed. No tab, account, microphone or network is required.
"""
from pathlib import Path
import argparse
import json
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = """<!doctype html><html lang="zh-Hans"><style>
body{margin:0;background:#0d2240} video{display:block;width:100vw;height:100vh;
background:linear-gradient(140deg,#0f2138,#12635d 130%)}
</style><video></video></html>"""
STUB = """() => {
  const video = document.querySelector("video")
  Object.defineProperties(video, {
    duration:{value:120}, currentTime:{value:1.2,writable:true},
    readyState:{value:4}, currentSrc:{value:"https://example.invalid/local.mp4"}
  })
  const attach = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (opts) {
    const root=attach.call(this,opts)
    if(this.localName.endsWith("overlay")) window.overlay=root
    return root
  }
  const port={onMessage:{addListener(f){window.receive=f}},onDisconnect:{addListener(){}},postMessage(){}}
  Object.assign(window.chrome, {
    runtime:{connect:()=>port,id:"fixture"},
    storage:{local:{get:async()=>({subtitleSize:30})},onChanged:{addListener(f){window.prefs=f}}}
  })
}"""
GLYPH = """() => {
  const span=overlay.querySelector(".line")
  if(!span || !span.firstChild)return null
  const range=new Range()
  range.setStart(span.firstChild,0);range.setEnd(span.firstChild,1)
  const r=range.getBoundingClientRect()
  return {x:r.x, y:r.y, width:r.width, height:r.height, text:span.textContent}
}"""


def run(path, mode, width=960, size=30, screenshots=None):
    pg = browser.new_page(viewport={"width":width,"height":max(310, int(width*9/16))})
    errors=[]
    pg.on("pageerror",lambda e:errors.append(str(e)))
    pg.set_content(FIXTURE)
    pg.evaluate(STUB)
    for name in ("labels.js","content.js"):
        pg.add_script_tag(path=path/name)
    pg.wait_for_function("window.receive && window.overlay")
    pg.evaluate("([mode,size])=>prefs({displayMode:{newValue:mode},subtitleSize:{newValue:size}},'local')",[mode,size])
    pg.evaluate("()=>receive({type:'status',status:{state:'live-on'}})")
    parts=["明天","明天早上","明天早上我们一起","明天早上我们一起去车站","明天早上我们一起去车站接从大阪回来的朋友。"]
    record=[]
    for i,text in enumerate(parts):
        pg.evaluate("([text,final])=>receive({type:'live', id:1,text,final})",[text,i==len(parts)-1])
        if mode != "final" or i == len(parts)-1:
            pg.wait_for_function("value=>overlay.querySelector('.line')?.textContent===value",arg=text,timeout=2600)
        else:
            pg.wait_for_timeout(100)
        record.append(pg.evaluate(GLYPH))
        if screenshots:
            screenshots.mkdir(exist_ok=True, parents=True)
            pg.screenshot(path=screenshots/f"{mode}-{i}.png")
    assert not errors,errors
    pg.close()
    return record


# Track changes and provisional messages feed the real overlay. Compare the
# rectangle of EVERY retained character, including the row-break boundary.
MEASURE = """() => {
    const line=overlay.querySelector(".line");
    if (!line?.firstChild) return null;
    const node=line.firstChild;
    const r=new Range(), points=[];
    for(let i=0;i<node.length;i++){
        r.setStart(node,i); r.setEnd(node,i+1);
        const g=r.getBoundingClientRect();
        points.push([g.left,g.top,g.right,g.bottom]);
    }
    return {points, text:node.data, font:getComputedStyle(line).fontSize};
}"""


def handoff(path, width=960, size=30):
    height=max(310,int(width*9/16))
    page=browser.new_page(viewport=dict(width=width,height=height))
    errors=[]
    page.on("pageerror",lambda err:errors.append(str(err)))
    try:
        page.set_content(FIXTURE)
        page.evaluate(STUB)
        for name in ("labels.js","content.js"):
            page.add_script_tag(path=path/name)
        page.wait_for_function("window.receive && window.overlay")
        page.evaluate("s=>prefs({subtitleSize:{newValue:s}},'local')",size)
        phrase="明天早上我们一起去车站接从大阪回来的朋友然后再去附近的餐厅吃饭吧"
        assert len(phrase)==32
        rows=[]
        def capture(expected):
            page.wait_for_function("s=>overlay.querySelector('.line')?.textContent===s",arg=expected,timeout=3000)
            row=page.evaluate(MEASURE)
            assert row['font']==f'{size}px',row
            assert all(0<=x<X<=width+1 and 0<=y<Y<=height+1 for x,y,X,Y in row['points']),row
            rows.append(row)
        for n in (2,7,12,16,17,18,25):
            page.evaluate("s=>receive({type:'preview',cues:[[1,4,s]]})",phrase[:n])
            capture(phrase[:n])
            if n==2:
                page.evaluate("()=>{window.originalNode=overlay.querySelector('.line').firstChild}")
            else:
                assert page.evaluate("()=>window.originalNode===overlay.querySelector('.line').firstChild")
        # A balanced line break in a timed track must not re-wrap a prefix.
        page.evaluate("s=>receive({type:'cues',cues:[[1,4,s],[6,9,'再见。']]})",phrase[:16]+"\n"+phrase[16:])
        capture(phrase)
        page.evaluate("()=>{const v=document.querySelector('video');v.currentTime=6.5;v.dispatchEvent(new Event('seeking'))}")
        capture("再见。")
        page.evaluate("()=>receive({type:'status',status:{state:'live-on'}})")
        for i,s in enumerate(("我们先走。","明天","明天早上","明天早上一起出发。")):
            page.evaluate("([s,id,final])=>receive({type:'live',id,text:s,final})",[s,min(i+1,2),i in (0,3)])
            capture(s)
        origin=rows[0]["points"][0]
        drift=[abs(r["points"][0][axis]-origin[axis]) for r in rows for axis in (0,1)]
        for a,b in zip(rows,rows[1:]):
            for ca,cb,pa,pb in zip(a['text'],b['text'],a['points'],b['points']):
                if ca!=cb:
                    break
                drift.extend(abs(p-q) for p,q in zip(pa,pb))
        assert not errors,errors
        assert max(drift)<0.5,(width,max(drift))
        return dict(width=width,size=size,frames=len(rows),max_drift_px=max(drift))
    finally:
        page.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--extension",type=Path,default=ROOT/"extension")
    parser.add_argument("--screens",type=Path)
    parser.add_argument("--chromium")
    args=parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True,executable_path=args.chromium)
        positions={}
        for mode in ["anchor","center","final"]:
            rows=run(args.extension,mode,screenshots=args.screens)
            positions[mode]=rows
            if mode=="final":
                assert not any(rows[:-1]) and rows[-1]
            else:
                assert all(rows), rows
                dx=max(r["x"] for r in rows)-min(r["x"] for r in rows)
                dy=max(r["y"] for r in rows)-min(r["y"] for r in rows)
                print(mode, "drift", dx, dy)
                if mode=="anchor":
                    assert dx<.5 and dy<.5, rows
                else:
                    assert dx>10, rows
        for width, size in [(400,22),(700,34),(1440,48)]:
            rows=run(args.extension,"anchor",width,size)
            assert all(row["x"]>=0 and abs(row["x"]-rows[0]["x"])<.5 for row in rows)
        positions["handoff"]=[handoff(args.extension,w,f) for w,f in ((400,22),(700,34),(960,30),(1440,48),(1920,56))]
        print("Track, seek, live, confirmed text",positions["handoff"])
        if args.screens:
            (args.screens/"positions.json").write_text(json.dumps(positions,ensure_ascii=False,indent=2),encoding="utf8")
        browser.close()
        print("Layout modes and 4 viewport sizes OK")
