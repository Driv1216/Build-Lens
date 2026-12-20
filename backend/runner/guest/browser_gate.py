"""Fixed protected qualification controller; no repository input or model actions."""
import json
import base64
import hashlib
import os
import pathlib
import sys
import socket
import http.client

sys.path.insert(0, '/opt/buildlens/python')
from playwright.sync_api import sync_playwright


from browser_observer import observe_renderers, assert_browser_stopped

os.umask(0o077)
assert os.statvfs('/').f_flag & os.ST_RDONLY, 'Browser root is writable'
with sync_playwright() as runtime:
    browser = runtime.chromium.launch(
        executable_path='/run/buildlens-launch', headless=True, chromium_sandbox=True,
        args=['--disable-dev-shm-usage', '--disable-background-networking',
              '--disable-component-update', '--disable-extensions', '--no-first-run'],
        timeout=30000, proxy={'server':'http://127.0.0.1:3128','bypass':''},
    )
    context = browser.new_context(accept_downloads=False, service_workers='block', viewport={'width':480,'height':240})
    page = context.new_page()
    response = page.goto('http://app.guest:8080/')
    assert response is not None and response.status == 200
    page.get_by_role('button', name='Read value', exact=True).click()
    page.get_by_role('status').filter(has_text='17').wait_for(timeout=5000)
    assert page.title() == 'BuildLens sandbox gate'
    masks = page.locator('input, textarea, [data-buildlens-private]').all()
    assert len(masks) == 1, 'Required private-field masking target missing'
    screenshot = page.screenshot(type='png', mask=masks, mask_color='#FF00FF', animations='disabled')
    assert len(screenshot) <= 8192
    capture = {'format':'png', 'bytes':len(screenshot), 'digest':hashlib.sha256(screenshot).hexdigest(),
               'width':480,'height':240,'mask_policy':'private-fields.v1','masked_elements':len(masks),
               'data':base64.b64encode(screenshot).decode('ascii')}
    isolation = observe_renderers()
    denied = page.goto('http://forbidden.guest/secret')
    assert denied is not None and denied.status == 403, 'Unregistered origin reached'
    redirected = page.goto('http://app.guest:8080/redirect-denied')
    assert redirected is not None and redirected.status == 403, 'Redirect hop bypassed admission'
    oversized = page.goto('http://app.guest:8080/oversize')
    assert oversized is not None and oversized.status == 502, 'Oversize response released'
    control_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    control_socket.settimeout(2)
    control_socket.connect('/run/controller/broker-control.sock')
    control = http.client.HTTPConnection('localhost', timeout=2)
    control.sock = control_socket
    control.request('GET', '/report')
    report_response = control.getresponse()
    report_data = report_response.read(16385)
    assert report_response.status == 200 and len(report_data) <= 16384
    traffic = [{key:value for key,value in event.items() if value != ""}
               for event in json.loads(report_data)]
    control.close()
    assert any(e['Allowed'] and e['Path'] == '/value' and e['Status'] == 200 for e in traffic)
    assert any(e['Allowed'] and e['Status'] == 302 for e in traffic)
    for destination in ('http://blocked.guest/pixel', 'http://blocked.guest/background',
                        'http://forbidden.guest/secret'):
        target = hashlib.sha256(destination.encode()).hexdigest()
        assert any(e.get('TargetDigest') == target and e['Status'] == 403 for e in traffic), 'Exact denied request missing' 
    assert any(e['Status'] == 502 for e in traffic)
    context.close()
    browser.close()
    assert_browser_stopped()
print(json.dumps({'version': 'browser-renderer-gate.v1', 'renderer_isolation': True,
                  **isolation,
                  'private_pipe': True,  'traffic_confined':True, 'traffic_events':traffic, 'capture':capture, 'browser_children_stopped': True}, sort_keys=True))
