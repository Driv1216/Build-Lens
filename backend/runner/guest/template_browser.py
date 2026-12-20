"""Fixed browser smoke on the qualified template's actual compiled login view."""
import json
import sys

sys.path.insert(0, '/opt/buildlens/python')
from playwright.sync_api import sync_playwright
from browser_observer import observe_renderers, assert_browser_stopped

with sync_playwright() as runtime:
    browser = runtime.chromium.launch(
        executable_path='/run/buildlens-launch', headless=True, chromium_sandbox=True,
        proxy={'server':'http://127.0.0.1:3128','bypass':''},
        args=['--disable-dev-shm-usage','--disable-background-networking',
              '--disable-component-update','--disable-extensions','--no-first-run'],
        timeout=30000,
    )
    context = browser.new_context(accept_downloads=False,service_workers='block')
    context.set_default_timeout(5000)
    page = context.new_page()
    response = page.goto('http://app.guest:8080/login',timeout=15000)
    assert response is not None and response.status == 200
    page.get_by_label('Email',exact=True).wait_for(timeout=10000)
    page.get_by_label('Password',exact=True).wait_for(timeout=10000)
    assert page.get_by_role('button',name='Log In',exact=True).is_enabled()
    page.get_by_label('Email',exact=True).fill('smoke.owner@example.com')
    page.get_by_label('Password',exact=True).fill('QualificationOnly_17')
    with page.expect_response(lambda response: response.url == 'http://api.guest:8000/api/v1/login/access-token',timeout=10000) as login_response:
        page.get_by_role('button',name='Log In',exact=True).click()
    assert login_response.value.status == 200, 'Login status: '+str(login_response.value.status)
    page.get_by_role('link',name='Items',exact=True).wait_for(timeout=10000)
    page.get_by_role('link',name='Items',exact=True).click()
    page.get_by_role('button',name='Add Item',exact=True).click()
    page.get_by_label('Title *',exact=True).fill('BuildLens scoped item')
    page.get_by_label('Description',exact=True).fill('Controlled fixture value')
    page.get_by_role('button',name='Save',exact=True).click()
    page.get_by_role('cell',name='BuildLens scoped item',exact=True).wait_for(timeout=10000)
    isolation = observe_renderers()
    context.close()
    browser.close()
    assert_browser_stopped()
print(json.dumps({'version':'template09-browser-smoke.v1','login_view':True,'item_visible':True,
                  'browser_children_stopped':True,**isolation},sort_keys=True))
