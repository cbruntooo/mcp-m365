"""Record actual synthetic-demo stdout as asciinema v2 plus an offline HTML player."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

root=Path(__file__).resolve().parents[1]
env=os.environ.copy()
env['PYTHONPATH']=str(root/'src')
started=time.monotonic()
process=subprocess.Popen([sys.executable,'-u',str(root/'scripts/portfolio_demo.py'),'--pace','1.5'],
                         cwd=root,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
events=[]
for line in process.stdout:
    events.append([round(time.monotonic()-started,3),'o',line.replace('\n','\r\n')])
code=process.wait()
if code:
    raise RuntimeError('Synthetic demo failed: '+process.stderr.read())
header={'version':2,'width':100,'height':32,'title':'M365 MCP synthetic access lifecycle',
        'env':{'TERM':'xterm-256color'},'duration':round(time.monotonic()-started,3)}
folder=root/'docs/demo';folder.mkdir(exist_ok=True)
(folder/'portfolio.cast').write_text('\n'.join(json.dumps(x) for x in [header,*events])+'\n')
encoded=json.dumps(events).replace('</','<\\/')
html='''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>M365 MCP - recorded synthetic demo</title><style>
body{margin:0;background:#101923;color:#e4edf5;font:16px system-ui,sans-serif}main{max-width:980px;margin:36px auto;padding:24px}
h1{font-size:30px}p{line-height:1.6;color:#b9ccdc}.tag{color:#5ce3bb}button{background:#5ce3bb;color:#101923;border:0;border-radius:6px;padding:12px 20px;margin:0 8px 16px 0;font:inherit;cursor:pointer}
pre{background:#071019;border:1px solid #334759;border-radius:10px;height:510px;overflow:auto;padding:20px;white-space:pre-wrap;font:14px/1.5 ui-monospace,monospace}a{color:#5ce3bb}</style>
<main><p class="tag">M365 MCP / PORTFOLIO DEMO</p><h1>Grant, review and remove mailbox access</h1>
<p>Recorded output from the real demo code using fictional users. Approval is simulated. No Microsoft tenant or Jira connection was used.</p>
<button id="play">Play</button><button id="reset">Restart</button><button id="all">Show full transcript</button><span id="time">0 s</span>
<pre id="terminal" tabindex="0" aria-label="Recorded terminal output"></pre>
<p>The workflow blocks an unapproved change, verifies grants, reports direct access, then removes and verifies permissions. Group-derived access is not calculated.</p>
<p>Source: <a href="https://github.com/cbruntooo/mcp-m365">cbruntooo/mcp-m365</a>. The companion portfolio.cast can also be played with asciinema.</p></main>
<script>const events=EVENTS;const terminal=document.querySelector('#terminal');let elapsed=0,index=0,playing=false,last=0;
const play=document.querySelector('#play');function draw(){while(index<events.length&&events[index][0]<=elapsed){terminal.textContent+=events[index++][2].replace(/\\r/g,'');terminal.scrollTop=terminal.scrollHeight;}document.querySelector('#time').textContent=elapsed.toFixed(1)+' s';if(index===events.length){playing=false;play.textContent='Play';}}
play.onclick=()=>{playing=!playing;play.textContent=playing?'Pause':'Play';};
document.querySelector('#reset').onclick=()=>{elapsed=0;index=0;terminal.textContent='';playing=false;play.textContent='Play';draw();};
document.querySelector('#all').onclick=()=>{elapsed=events.at(-1)[0];draw();};
function frame(t){if(playing){elapsed+=(t-last)/1000;draw();}last=t;requestAnimationFrame(frame);}requestAnimationFrame(frame);</script></html>'''
(folder/'index.html').write_text(html.replace('EVENTS',encoded))
print('Recorded',len(events),'actual output events to docs/demo/portfolio.cast and docs/demo/index.html')
