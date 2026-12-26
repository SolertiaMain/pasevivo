import re
import subprocess

from app.templates import admin_page, dashboard_page, login_page, operations_page, scan_page, promotions_page


def test_staff_login_page_is_safe_and_uses_json_login_contract():
    page = login_page("/dashboard", "https://cafe.example", "Bruma <Café>")
    assert 'id="staff-login"' in page
    assert "/api/staff/login" in page
    assert 'staff_key' in page
    assert "sessionStorage" not in page
    assert "unsafe-inline" not in page
    assert "<Café>" not in page


def test_dashboard_has_required_metric_slots_and_no_bearer_links():
    page = dashboard_page("Bruma", "https://cafe.example")
    for marker in ("Dashboard analítico", 'id="total"', 'id="blocked"',
                   'id="visits-7d"', 'id="visits-30d"', 'id="generated"',
                   'id="redeemed"', 'id="available"', 'id="inactive"',
                   "/api/analytics"):
        assert marker in page
    assert "scan_token" not in page


def test_operations_has_retry_table_and_csrf_header():
    page = operations_page("Bruma", "https://cafe.example")
    assert "Centro de operaciones" in page
    assert 'id="operation-rows"' in page
    assert "/api/operations/jobs/" in page
    assert "X-CSRF-Token" in page
    assert "credentials:'same-origin'" in page


def test_promotion_requests_initialize_cookie_csrf():
    page = promotions_page("Bruma", "https://cafe.example")
    assert "'X-CSRF-Token':promoCsrf" in page
    assert "promoCsrf=sessionData.csrf_token" in page
    assert "loadPromotions().catch" in page


def test_scan_page_uses_cookie_csrf_and_profile_contract():
    customer = {"name": "Ana", "customer_number": "001", "stamps": 2,
                "rewards_available": 1, "birthday_rewards_available": 0,
                "lifetime_stamps": 2, "status": "active", "phone": "1",
                "email": "ana@example.com", "birth_date": "", "favorite_drink": "",
                "updated_tag": 7}
    page = scan_page(customer, "Bruma", "https://cafe.example", "scan-token")
    assert "profile-editor" in page
    assert page.index("profile-editor") < page.rindex("</main>")
    assert "/profile" in page and "/block" in page and "/reactivate" in page
    assert "If-Match" in page and "X-CSRF-Token" in page
    assert 'id="stamp-key"' not in page and 'id="redeem-key"' not in page
    assert "sessionStorage.getItem" not in page
    assert 'id="movement-error"' in page
    assert "new FormData(form)" in page
    assert "Accept:'application/json'" in page
    assert "/staff/customers/" in page


def test_scanner_lookup_accepts_bc_qr_and_staff_url_with_node():
    page = admin_page("Bruma", "https://cafe.example/stage")
    script = re.search(r"function customerForCode\(value\)\{.*?\n \}", page, re.S).group(0)
    open_customer = re.search(r"function openCustomer\(customer\)\{.*?\}", page, re.S).group(0)
    harness = f"""
const calls=[];
const window={{location:{{origin:'https://cafe.example',assign(value){{calls.push(value)}}}}}};
const base='https://cafe.example/stage';
function rememberKey(){{}}
function stopScanner(){{calls.push('stop')}}
const customers=[{{customer_number:'001',staff_scan_url:'https://cafe.example/stage/staff/customers/001/scan'}},{{customer_number:'002',staff_scan_url:'https://cafe.example/stage/staff/customers/002/scan'}}];
{script}
{open_customer}
if(customerForCode('BC-001')?.customer_number!=='001') throw Error('BC lookup');
if(customerForCode('001')?.customer_number!=='001') throw Error('numeric padded lookup');
if(customerForCode('1')?.customer_number!=='001') throw Error('numeric lookup');
if(customerForCode('https://cafe.example/stage/scan/002/secret')?.customer_number!=='002') throw Error('QR lookup');
if(customerForCode('https://cafe.example/stage/staff/customers/001/scan')?.customer_number!=='001') throw Error('staff URL lookup');
if(customerForCode('https://evil.example/scan/001/secret')) throw Error('cross origin accepted');
if(customerForCode('https://cafe.example/evil/scan/001/secret')) throw Error('malicious prefix accepted');
if(customerForCode('https://cafe.example/scan/002/secret')) throw Error('missing stage prefix accepted');
if(customerForCode('https://cafe.example/stage/customers/001/scan')) throw Error('wrong path accepted');
if(customerForCode('BC-999')) throw Error('unknown customer accepted');
openCustomer(customers[0]);
if(calls[calls.length-1]!==customers[0].staff_scan_url) throw Error('staff navigation');
"""
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "window.location.assign(customer.staff_scan_url)" in page
