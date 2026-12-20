"""Closed semantic operations, native per-probe admission, protected FastAPI boundaries."""
import base64
import hashlib
import json
import sys
from http.client import HTTPConnection
from urllib.parse import urlsplit

sys.path.insert(0, '/opt/buildlens/python')
from playwright.sync_api import sync_playwright, expect
from browser_observer import observe_renderers, assert_browser_stopped
from browser_policy import Episode, digest

with open('/run/controller/scenario.json') as source:
    scenario = json.load(source)
episode = Episode(scenario)
values, completed, boundaries, network, console = {}, [], [], [], []
requests = {}
value_sequences = {}
current = ''
sequence = 0
bearer = ''


def request_seen(request):
    global sequence
    parsed = urlsplit(request.url)
    if parsed.netloc != 'api.guest:8000' or not parsed.path.startswith('/api/v1/items/'):
        return
    sequence += 1
    relation = 'request-' + str(sequence)
    requests[request] = (relation, current)
    if scenario.get('observation_mode') != 'fastapi_boundary.v1':
        return
    fields = {}
    try:
        data = request.post_data_json
        if isinstance(data, dict):
            fields = {k: digest(data[k]) for k in ('title', 'description') if k in data}
    except Exception:
        pass
    if scenario.get('observation_mode') == 'fastapi_boundary.v1' and len(boundaries) < 48:
        boundaries.append({'boundary': 'request', 'relationship': relation, 'step': current,
                           'sequence': sequence, 'path': parsed.path, 'method': request.method, 'fields': fields})


def response_seen(response):
    global sequence
    request = response.request
    if request not in requests:
        return
    relation, step = requests[request]
    if len(network) < 32:
        network.append({'path': urlsplit(response.url).path[:200], 'status': response.status})
    if scenario.get('observation_mode') != 'fastapi_boundary.v1':
        return
    sequence += 1
    fields = {}
    try:
        if len(response.body()) <= 65536:
            data = response.json()
            if isinstance(data, dict):
                fields = {k: digest(data[k]) for k in ('title', 'description') if k in data}
    except Exception:
        pass
    if scenario.get('observation_mode') == 'fastapi_boundary.v1' and len(boundaries) < 48:
        boundaries.append({'boundary': 'response', 'relationship': relation, 'step': step,
                           'sequence': sequence, 'status': response.status, 'fields': fields})


visual = scenario.get('visual')
sensitive = 'input,textarea,select,[data-private],[contenteditable],[autocomplete],iframe,canvas,video,[aria-hidden=true]'
# Resolve exactly one accessible target via the protected protocol. No application JS
# globals, DOM snapshots, attributes, names or text enter the retained projection.
def project(cdp):
    frame = cdp.send('Page.getFrameTree')['frameTree']['frame']['id']
    world = cdp.send('Page.createIsolatedWorld', {'frameId':frame,'worldName':'buildlens-projection'})['executionContextId']
    root = cdp.send('DOM.getDocument', {'depth':0})['root']['nodeId']
    selector = next(a['locator'] for a in scenario['actions'] if a['id']==visual['target'])
    params = {'nodeId':root, 'role':selector['role']}
    if selector['name']:
        params['accessibleName']=selector['name']
    nodes = [n for n in cdp.send('Accessibility.queryAXTree',params)['nodes'] if not n.get('ignored')]
    if len(nodes)>1:
        raise ValueError('Ambiguous target')
    target = None
    if nodes:
        target = cdp.send('DOM.resolveNode',{'backendNodeId':nodes[0]['backendDOMNodeId'],
            'executionContextId':world})['object']['objectId']
    expression = """function(selector) {
        const rect = b => [b.x,b.y,b.width,b.height].map(x=>Math.round(x*100)/100);
        const masks = [...document.querySelectorAll(selector)].flatMap(el=>
            [...el.getClientRects()].map(rect)).filter(([x,y,w,h])=>w>0 && h>0 &&
            x<innerWidth && y<innerHeight && x+w>0 && y+h>0);
        if(masks.length>32) throw Error();
        const basic={masks,viewport:[innerWidth,innerHeight,devicePixelRatio]};
        if (!(this instanceof Element)) return {...basic, present:null};
        if (this.closest(selector) || this.closest('[hidden]')) throw Error();
        const box = this.getBoundingClientRect(), css=getComputedStyle(this);
        let alpha=1, clipped=false, complex=false;
        for (let el=this;el;el=el.parentElement) {
            const s=getComputedStyle(el);
            alpha*=Number(s.opacity);
            complex ||= s.filter!=='none' || s.clipPath!=='none' || s.maskImage!=='none' ||
                s.transform!=='none' || s.mixBlendMode!=='normal';
            if(el!==this && (s.overflowX!=='visible'||s.overflowY!=='visible')){
                const b=el.getBoundingClientRect();
                clipped ||= b.left>box.left || b.right<box.right || b.top>box.top || b.bottom<box.bottom;
            }
        }
        const hit=[];
        for(const x of [.2,.5,.8]) for(const y of [.2,.5,.8]){
            const el=document.elementFromPoint(box.x+x*box.width,box.y+y*box.height);
            hit.push(!!el && this.contains(el));
        }
        const declarations=[];
        let simple=!this.style.length && !this.getAnimations().length && document.styleSheets.length<=24 &&
            !document.adoptedStyleSheets.length && this.getRootNode()===document;
        const counts=new Map();
        for(const sheet of [...document.styleSheets].slice(0,24)){
            let rules;
            if(sheet.disabled || sheet.media.length){simple=false;continue}
            try{rules=sheet.cssRules}catch{simple=false;continue}
            if(rules.length>256)simple=false;
            for(const rule of [...rules].slice(0,256)){
                if(!(rule instanceof CSSStyleRule)){simple=false;continue}
                if(rule.cssRules?.length || rule.selectorText.includes(':'))simple=false;
                if(!this.matches(rule.selectorText))continue;
                if(rule.style.getPropertyValue('all')) simple=false;
                for(const key of ['display','opacity','width','height','min-width','max-width',
                    'position','left','top','overflow','pointer-events','visibility','z-index']){
                    const value=rule.style.getPropertyValue(key);
                    if(value)counts.set(key,(counts.get(key)||0)+1);
                    if(value && declarations.length<64 && rule.selectorText.length<128 && value.length<128)
                        declarations.push([rule.selectorText,key,value]);
                }
            }
        }
        // Restrict winner claims to unique literal properties with matching computed values.
        const winners=simple ? declarations.filter(([selector,key,value])=>
            ['opacity','display','visibility','pointer-events','position'].includes(key) &&
            counts.get(key)===1 && css.getPropertyValue(key)===value) : [];
        return {...basic,declarations,winners,present:true,box:rect(box),boxes:this.getClientRects().length>0,
            opacity:Math.round(alpha*1000)/1000,visible:css.visibility==='visible',
            pointer:css.pointerEvents!=='none',disabled:this.matches(':disabled,[aria-disabled=true]'),
            focusable:this.tabIndex>=0,focused:document.activeElement===this,
            clipped,complex,hit,display:['none','flex','grid','block','inline','inline-block'].includes(css.display)?css.display:'other'};
    }"""
    args={'functionDeclaration':expression,'arguments':[{'value':sensitive}],'returnByValue':True}
    if target:
        args['objectId']=target
    else:
        args['executionContextId']=world
    projection=cdp.send('Runtime.callFunctionOn',args)['result']['value']
    projection['declarations']=[digest(d) for d in projection.get('declarations',[])]
    projection['winners']=[digest(d) for d in projection.get('winners',[])]
    return projection


def viewport_capture(context,page,started):
    import time
    cdp=context.new_cdp_session(page)
    cdp.send('DOM.enable')
    cdp.send('Accessibility.enable')
    normalized=visual['policy']=='normalized'
    def shot():
        data=page.screenshot(type='png',full_page=False,scale='device',
            animations='disabled' if normalized else 'allow',caret='hide' if normalized else 'initial',
            mask=[page.locator(sensitive)],mask_color='#FF00FF',timeout=5000)
        if not 0<len(data)<=245760:
            raise ValueError('Compressed capture limit')
        return data
    trial=None
    if visual['interaction']=='tab':
        page.keyboard.press('Tab')
    if visual['interaction']=='pointer_trial':
        selector=next(a['locator'] for a in scenario['actions'] if a['id']==visual['target'])
        try:
            page.get_by_role(selector['role'],name=selector['name'] or None,exact=True).click(trial=True,timeout=1500)
            trial=True
        except Exception:
            trial=None
    pre=project(cdp)
    image=shot()
    post=project(cdp)
    stable=False
    if visual['policy'] in ('native','reduced'):
        page.wait_for_timeout(80)
        stable=shot()==image and project(cdp)==post
    elapsed=int((time.monotonic()-started)*1000)
    if visual['policy']=='transient' and elapsed>visual['window_ms']:
        raise ValueError('Missed observation window')
    return dict(version=visual['version'],mime='image/png',masked=True,
        policy=visual['policy'],target=visual['target'],state=visual['state'],mask=visual['mask'],
        width=visual['width']*visual['dsf'],height=visual['height']*visual['dsf'],
        elapsed_ms=elapsed,trial=trial,pre=pre,post=post,stable=stable,digest=hashlib.sha256(image).hexdigest(),
        data=base64.b64encode(image).decode())


with sync_playwright() as runtime:
    browser = runtime.chromium.launch(
        executable_path='/run/buildlens-launch', headless=True, chromium_sandbox=True,
        proxy={'server': 'http://127.0.0.1:3128', 'bypass': ''},
        args=['--disable-dev-shm-usage', '--disable-background-networking',
              '--disable-component-update', '--disable-extensions', '--no-first-run'], timeout=30000)
    context = browser.new_context(accept_downloads=False, service_workers='block', **(dict(viewport={'width':visual['width'],'height':visual['height']},device_scale_factor=visual['dsf'],
        reduced_motion='reduce' if visual['policy']=='reduced' else 'no-preference')
        if visual else dict(viewport={'width': 1280, 'height': 720})))
    context.set_default_timeout(5000)
    page = context.new_page()
    page.on('request', request_seen)
    page.on('response', response_seen)
    # Console text remains private. Only bounded categories enter policy evidence.
    page.on('console', lambda message: console.append(message.type) if len(console) < 32 else None)
    page.on('dialog', lambda dialog: dialog.dismiss())
    page.on('popup', lambda popup: popup.close())
    page.route('**/*', lambda route: route.abort() if route.request.frame != page.main_frame else route.continue_())

    def perform(action, selected=False):
        global current, bearer, sequence
        current = action['id']
        episode.admit(action, selected)
        kind = action['kind']
        value = None
        if kind == 'fixture_login':
            page.goto('http://app.guest:8080/login', timeout=15000)
            page.get_by_label('Email', exact=True).fill('smoke.owner@example.com')
            page.get_by_label('Password', exact=True).fill('QualificationOnly_17')
            with page.expect_response(lambda r: r.url == 'http://api.guest:8000/api/v1/login/access-token', timeout=10000) as response:
                page.get_by_role('button', name='Log In', exact=True).click()
            assert response.value.status == 200
            bearer = response.value.json()['access_token']
            page.get_by_role('link', name='Items', exact=True).wait_for()
        elif visual and kind == 'dom':
            value=None
        elif kind == 'navigate':
            response = page.goto('http://app.guest:8080' + action['value'], timeout=15000)
            assert response is not None and response.status == 200
        elif kind == 'http':
            # The protected broker accepts absolute-form HTTP, never CONNECT tunnels.
            client = HTTPConnection('127.0.0.1', 3128, timeout=5)
            try:
                client.request('GET', 'http://api.guest:8000' + action['value'],
                               headers={'Authorization': 'Bearer ' + bearer})
                response = client.getresponse()
                payload = response.read(65537)
                assert len(payload) <= 65536
                data = json.loads(payload)
                status = response.status
            finally:
                client.close()
            if isinstance(data, dict) and isinstance(data.get('data'), list):
                data = data['data']
            rows = data if isinstance(data, list) else [data]
            assert len(rows) <= 16
            value = {'status': status, 'rows': [{k: row[k] for k in ('title', 'description') if k in row and isinstance(row[k], (str, type(None))) and (row[k] is None or len(row[k]) <= 512)} for row in rows if isinstance(row, dict)]}
        elif kind == 'console':
            value = list(console)
        elif kind == 'network':
            value = list(network)
        else:
            selector = action['locator']
            if selector['by'] == 'role':
                locator = page.get_by_role(selector['role'], name=selector['name'] or None, exact=True)
            elif selector['by'] == 'label':
                locator = page.get_by_label(selector['name'], exact=True)
            else:
                locator = page.get_by_text(selector['name'], exact=True)
            expect(locator).to_have_count(selector['count'])
            if selector['index'] is not None:
                locator = locator.nth(selector['index'])
            if kind == 'click':
                locator.click()
            elif kind == 'fill':
                locator.fill(action['value'])
                value = locator.input_value()
            elif kind == 'select':
                locator.select_option(action['value'])
                value = locator.input_value()
            elif kind == 'wait':
                locator.wait_for(state='visible')
            elif kind == 'dom':
                locator.wait_for(state='visible')
                assert locator.count() == 1, 'Ambiguous observation target'
                value = locator.inner_text()
                assert len(value) <= 1024, 'DOM observation limit'
            else:
                raise ValueError('Unregistered browser action')
        sequence += 1
        value_sequences[action["id"]] = sequence
        episode.observed(action, value)
        if not visual and kind in {'dom', 'http', 'console', 'network'}:
            values[action['id']] = value
        completed.append(action['id'])
        return value

    for index, action in enumerate(scenario['actions']):
        episode.prefix(index, perform(action))
    import time
    event_time=time.monotonic()
    while scenario.get('exploration'):
        action = episode.next()
        if action is None:
            break
        perform(action, True)
    capture = viewport_capture(context,page,event_time) if visual else None
    if scenario.get('capture'):
        image = page.screenshot(type='png', clip={'x': 0, 'y': 0, 'width': 480, 'height': 270}, animations='disabled', mask=[page.locator('input, textarea, [data-private], [contenteditable]')])
        assert len(image) <= 24576, 'Capture allowance exceeded'
        capture = {'mime': 'image/png', 'masked': True, 'digest': hashlib.sha256(image).hexdigest(), 'data': base64.b64encode(image).decode()}
    isolation = observe_renderers()
    context.close()
    browser.close()
    assert_browser_stopped()
if visual:
    print(json.dumps(dict(version='protected-browser-observation.v1', observer='protected_browser',
        values={}, completed_actions=completed, capture=capture, browser_children_stopped=True,
        renderer_isolation=isolation['renderer_isolation']),sort_keys=True))
else:
    print(json.dumps({'version': 'protected-browser-observation.v1', 'observer': 'protected_browser',
                  'values': values, 'variant': scenario.get('observation_mode', 'standard'), 'completed_actions': completed, 'boundaries': boundaries,
                  'value_sequences': value_sequences, 'journal': episode.journal, 'surviving': sorted(episode.surviving), 'capture': capture,
                  'browser_children_stopped': True, **isolation}, sort_keys=True))
