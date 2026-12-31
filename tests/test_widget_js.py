"""Проверка браузерной логики без имитации серверной доступности Telegram."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest


def test_widget_js_refresh_stale_snapshot_and_retry():
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is not installed')
    raw = Path('app/assets/accounts-widget.html').read_text()
    script = re.search(r'<script>(.*?)</script>',raw,re.S).group(1)
    harness = '''
const assert=require('node:assert/strict');
const elements={};
const element=id=>elements[id]??=( {textContent:'',disabled:false,addEventListener:(name,fn)=>elements[id].click=fn} );
global.document={getElementById:element};
let resolveRequest;
global.TelegramWidget={chatData:JSON.stringify({v:1,r:10,total:5,ok:3,dead:1,sold:2}),
 onEvent:(name,fn)=>global.onData=fn,ready:()=>global.ready=true,
 request:(data)=>{assert.equal(data,'v1:overview');return new Promise(resolve=>resolveRequest=resolve);}};
'''
    checks = '''
(async()=>{
assert.equal(global.ready,true);assert.equal(elements.total.textContent,5);
TelegramWidget.chatData=JSON.stringify({v:1,r:9,total:2,ok:1,dead:0,sold:1});onData();
assert.equal(elements.total.textContent,5);
elements.refresh.click();assert.equal(elements.refresh.disabled,true);
resolveRequest({result:JSON.stringify({v:1,r:11,total:6,ok:4,dead:1,sold:3})});
await new Promise(r=>setImmediate(r));
assert.equal(elements.total.textContent,6);assert.equal(elements.refresh.disabled,false);
elements.refresh.click();resolveRequest({result:'{"error":"unavailable"}'});
await new Promise(r=>setImmediate(r));assert.equal(elements.refresh.textContent,'Повторить');
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run([node,'-e',harness+script+checks],capture_output=True,text=True,timeout=10)
    assert result.returncode == 0,result.stderr
