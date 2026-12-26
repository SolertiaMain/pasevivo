from __future__ import annotations

import html
import json
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .membership import REWARD_TARGET, cafe_today, customer_summary, is_birthday_on, directions_url
from .config import get_settings
from .purchases import MENU_ITEMS, PANECITOS, EXTRAS
from .wallet_pass import WalletPassService


def _safe(value: object) -> str:
    return html.escape(str(value), quote=True)


def _json(value: object) -> str:
    """Serialize data for a script context without permitting HTML breakouts."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _nonce() -> str:
    try:
        from .security import csp_nonce
        return _safe(csp_nonce())
    except (ImportError, AttributeError):
        return ""


def _shell(title: str, cafe_name: str, base_url: str, body: str, *, hero: str = "") -> str:
    base = _safe(base_url.rstrip("/"))
    nav = f'''<header class="nav"><a class="logo" href="{base}/" aria-label="Kafenika, inicio"><img class="brand-logo" src="{base}/assets/kafenika/logo@3x.png" alt="Kafenika Coffee Rehab"><span class="brand-name">{_safe(cafe_name)}</span></a>
    <nav class="staff-nav" aria-label="Navegación principal"><a href="{base}/#registro">Registrarse</a><a href="{base}/menu">Menú</a></nav>
    <button class="nav-logout btn secondary" id="staff-logout" type="button" hidden>Cerrar sesión</button></header>'''
    logout_script = '''<script nonce="__NONCE__">window.refreshStaffSession=async()=>{const logout=document.getElementById('staff-logout');try{const response=await fetch('__BASE__/api/staff/session',{credentials:'same-origin',cache:'no-store'}),data=await response.json();logout.hidden=!data?.authenticated;if(data?.authenticated){logout.onclick=async()=>{await fetch('__BASE__/api/staff/logout',{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'X-CSRF-Token':data.csrf_token||''}});location.reload()}}}catch(error){if(logout)logout.hidden=true}};window.addEventListener('pageshow',event=>{if(event.persisted)location.reload();else window.refreshStaffSession()});refreshStaffSession();</script>'''.replace('__NONCE__', _nonce()).replace('__BASE__', base)
    settings = get_settings()
    footer = f'<footer class="site-footer"><a href="{_safe(directions_url(settings.cafe_address))}" target="_blank" rel="noopener noreferrer">{_safe(settings.cafe_address)} · Cómo llegar</a><a href="{_safe(settings.cafe_instagram)}" target="_blank" rel="noopener noreferrer">Instagram</a><a href="{base}/privacidad">Aviso de privacidad</a></footer>'
    return f'''<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
    <meta name="theme-color" content="#0057d9"><meta name="description" content="Kafenika Coffee Rehab · tarjeta digital de sellos y menú."><title>{_safe(title)}</title><link rel="icon" type="image/png" href="{base}/assets/kafenika/icon@2x.png"><style>{CSS}</style></head>
    <body style="--hero-image:url('{_safe(hero)}')"><div class="site">{nav}{body}{footer}</div>{logout_script}</body></html>'''


def purchases_page(cafe_name: str, base_url: str, minimum_cents: int = 15000) -> str:
    """Render the staff-wide ticket ledger (implementation lives separately)."""
    from .purchase_templates import purchases_page as _purchases_page
    return _purchases_page(cafe_name, base_url, minimum_cents)


CSS = r'''
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700;800;900&display=swap');
:root{--espresso:#382217;--coffee:#6d3e27;--latte:#d8ad78;--cream:#f6efe4;--paper:#fffaf3;--olive:#5d6844;--line:#dfd2c1;--muted:#756b62;--danger:#9c4537}*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;color:var(--espresso);background:var(--cream);font-family:"DM Sans",system-ui,sans-serif}.site{min-height:100vh}.nav{position:sticky;top:0;z-index:20;display:grid;grid-template-columns:1fr auto auto;align-items:center;height:76px;padding:0 clamp(20px,5vw,76px);border-bottom:1px solid #ffffff80;background:#f7f0e7e8;backdrop-filter:blur(16px)}.logo{display:flex;align-items:center;gap:10px;color:var(--espresso);font-family:Fraunces,Georgia,serif;font-size:21px;font-weight:650;text-decoration:none}.bean{display:grid;width:30px;height:30px;place-items:center;border-radius:50%;color:var(--cream);background:var(--espresso);transform:rotate(-22deg)}.nav nav{display:flex;gap:32px}.nav nav a{color:#5d5048;font-size:13px;font-weight:600;text-decoration:none}.nav-cta{justify-self:end;padding:11px 17px;border-radius:999px;color:#fff;background:var(--espresso);font-size:12px;font-weight:700;text-decoration:none}.landing{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(390px,.9fr);min-height:calc(100vh - 76px)}.hero{position:relative;display:flex;align-items:flex-end;min-height:690px;padding:clamp(36px,7vw,96px);overflow:hidden;background:#765139 var(--hero-image) center/cover}.hero:after{content:"";position:absolute;inset:0;background:linear-gradient(180deg,#20120714 10%,#24140bbd 100%)}.hero-copy{position:relative;z-index:1;max-width:680px;color:#fff}.kicker{margin:0 0 18px;color:#f0cda1;font-size:11px;font-weight:700;letter-spacing:.18em;text-transform:uppercase}.hero h1,.section-head h1,h1,h2,h3{font-family:Fraunces,Georgia,serif}.hero h1{max-width:650px;margin:0;font-size:clamp(48px,6vw,88px);font-weight:500;letter-spacing:-.045em;line-height:.93}.hero p{max-width:510px;margin:25px 0 0;color:#f5e9dc;font-size:16px;line-height:1.65}.benefits{display:flex;gap:26px;margin-top:30px}.benefits span{font-size:12px;font-weight:600}.benefits span:before{content:"✓";display:inline-grid;width:21px;height:21px;margin-right:8px;place-items:center;border:1px solid #ffffff66;border-radius:50%}.register-side{display:grid;place-items:center;padding:54px clamp(24px,5vw,72px);background:var(--cream)}.register-card{width:min(100%,520px)}.register-card h2{margin:0;font-size:clamp(34px,4vw,53px);font-weight:500;line-height:1}.register-card>.intro{margin:17px 0 30px;color:var(--muted);font-size:14px;line-height:1.6}.step{display:inline-flex;align-items:center;gap:9px;margin-bottom:18px;color:var(--coffee);font-size:10px;font-weight:700;letter-spacing:.15em;text-transform:uppercase}.step:before{content:"01";display:grid;width:31px;height:31px;place-items:center;border:1px solid var(--latte);border-radius:50%}.form-grid{display:grid;grid-template-columns:1fr 1fr;gap:17px 13px}.full{grid-column:1/-1}.field label{display:block;margin-bottom:7px;color:#5e5148;font-size:10px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}.field input,.field select,.key-input{width:100%;min-height:48px;padding:12px 14px;border:1px solid var(--line);border-radius:10px;color:var(--espresso);background:#fffdf9;font:inherit;font-size:14px;outline:none}.field input:focus,.field select:focus,.key-input:focus{border-color:#a9794e;box-shadow:0 0 0 3px #d9ae7b29}.optional{color:#9c9085;font-weight:500;text-transform:none}.terms{margin:2px 0 0;color:#857970;font-size:10px;line-height:1.5}.btn{display:inline-flex;min-height:50px;align-items:center;justify-content:center;gap:9px;padding:12px 18px;border:0;border-radius:10px;color:#fff;background:var(--espresso);font:inherit;font-size:13px;font-weight:700;text-decoration:none;cursor:pointer}.btn:hover{background:#51301f}.btn.secondary{border:1px solid var(--line);color:var(--espresso);background:transparent}.btn.gold{color:#352117;background:var(--latte)}.error,.notice{padding:12px 14px;border:1px solid #d7a093;border-radius:10px;color:#842f25;background:#fff1ec;font-size:12px}.section{width:min(1160px,calc(100% - 40px));margin:0 auto;padding:72px 0}.section-head{display:flex;align-items:end;justify-content:space-between;gap:30px;margin-bottom:34px}.section-head h1{margin:0;font-size:clamp(38px,5vw,64px);font-weight:500;letter-spacing:-.035em}.section-head p{max-width:500px;color:var(--muted);line-height:1.6}.menu-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.menu-card{min-height:240px;padding:26px;border:1px solid var(--line);border-radius:20px;background:var(--paper)}.menu-card .price{float:right;color:var(--coffee);font-weight:700}.menu-card .icon{display:grid;width:54px;height:54px;margin-bottom:42px;place-items:center;border-radius:50%;background:#eadbc6;font-size:25px}.menu-card h3{margin:0 0 9px;font-size:24px}.menu-card p{color:var(--muted);font-size:13px;line-height:1.55}.tag{display:inline-block;margin-top:12px;padding:5px 8px;border-radius:99px;color:var(--olive);background:#e8eadf;font-size:9px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}.loyalty-wrap{width:min(920px,calc(100% - 36px));margin:54px auto}.loyalty-card{overflow:hidden;border-radius:28px;color:#fff;background:var(--espresso);box-shadow:0 26px 80px #42281833}.loyalty-top{display:flex;justify-content:space-between;padding:28px 32px;border-bottom:1px solid #ffffff1f}.loyalty-top .logo{color:#fff}.customer-id{color:#d7b181;font-size:11px;font-weight:700;letter-spacing:.12em}.loyalty-body{display:grid;grid-template-columns:1.35fr .65fr;gap:30px;padding:42px 32px}.loyalty-body h1{margin:0 0 8px;font-size:44px;font-weight:500}.loyalty-body p{margin:0;color:#d8c8bb}.stamps{display:grid;grid-template-columns:repeat(5,1fr);gap:11px;margin:34px 0}.stamp{display:grid;aspect-ratio:1;place-items:center;border:1px dashed #bc9872;border-radius:50%;color:#9c7c60;font-size:20px}.stamp.filled{border-style:solid;color:#352117;background:#d8ad78}.reward-box{display:grid;place-items:center;padding:26px;border:1px solid #ffffff22;border-radius:18px;background:#ffffff0a;text-align:center}.reward-box strong{font-family:Fraunces,serif;font-size:76px;font-weight:500}.reward-box span{color:#d8c8bb;font-size:11px;letter-spacing:.12em;text-transform:uppercase}.actions{display:flex;flex-wrap:wrap;gap:11px;padding:0 32px 32px}.fine{margin:18px 0;color:var(--muted);font-size:11px;line-height:1.5}.scan-layout{display:grid;grid-template-columns:1fr .8fr;gap:24px}.panel{padding:28px;border:1px solid var(--line);border-radius:20px;background:var(--paper)}.panel h2{margin-top:0;font-size:30px}.scan-actions{display:grid;gap:12px}.scan-actions form{display:grid;gap:10px}.summary-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:24px}.summary-card{padding:20px;border:1px solid var(--line);border-radius:14px;background:var(--paper)}.summary-card strong{display:block;font-family:Fraunces,serif;font-size:34px}.summary-card span{color:var(--muted);font-size:11px}.table-wrap{overflow:auto;border:1px solid var(--line);border-radius:16px;background:var(--paper)}table{width:100%;border-collapse:collapse}th,td{padding:15px 17px;border-bottom:1px solid var(--line);text-align:left;font-size:13px;white-space:pre-line}th{color:var(--muted);font-size:10px;letter-spacing:.09em;text-transform:uppercase}td a{color:var(--coffee);font-weight:700}.access{max-width:440px;margin:70px auto;text-align:center}.access form{display:grid;gap:12px;margin-top:24px}.success-banner{margin-bottom:20px;padding:18px;border-radius:14px;color:#2f5331;background:#e8f2e5}.admin-tools{display:grid;grid-template-columns:minmax(0,.75fr) minmax(0,1.25fr);gap:24px;margin-bottom:24px}.scanner-actions{display:grid;grid-template-columns:1fr 1fr;gap:12px}.lookup-form{display:flex;gap:8px}.lookup-form .key-input{min-width:0}.scanner-shell{position:relative;overflow:hidden;margin-top:18px;border-radius:16px;background:#160f0b}.scanner-shell video{display:block;width:100%;min-height:260px;max-height:420px;object-fit:cover}.scan-guide{position:absolute;inset:14% 17%;border:3px solid #f3d29f;border-radius:22px;box-shadow:0 0 0 999px #120b0780;pointer-events:none}.scanner-stop{position:absolute;right:14px;bottom:14px}.scanner-status{min-height:22px;margin:12px 0 0;color:var(--muted);font-size:12px}.scanner-status.error-text{color:var(--danger)}.history-section{margin-top:42px}.history-head{display:flex;align-items:end;justify-content:space-between;gap:20px;margin-bottom:16px}.history-head h2{margin:0;font-size:34px}.history-head p{margin:0;color:var(--muted);font-size:12px}.movement{display:inline-flex;padding:5px 9px;border-radius:99px;color:var(--coffee);background:#f1e2d1;font-size:10px;font-weight:700}.legacy-balance{color:var(--muted);font-size:11px}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.movement-cell{color:var(--coffee);font-weight:700}
.cashier-alert{display:flex;align-items:center;gap:16px;margin-bottom:22px;padding:20px 22px;border:2px solid #c6975d;border-radius:18px;background:#fff4df;box-shadow:0 10px 30px #6d3e2714}.cashier-alert .alert-icon{font-size:34px;line-height:1}.cashier-alert strong{display:block;margin-bottom:4px;font-family:Fraunces,Georgia,serif;font-size:23px}.cashier-alert p{margin:0;color:#665344;font-size:13px;line-height:1.5}.cashier-alert.birthday{border-color:#b66d79;background:#fff0f2}.cashier-alert.reward{border-color:#77915b;background:#eff5e9}.wallet-action{width:218px;min-height:50px}.actions form.wallet-action>.btn{width:100%}.google-wallet-button{display:flex;height:50px;align-items:center;justify-content:center;padding:0;text-decoration:none}.google-wallet-button img{display:block;width:100%;height:auto}
.secure-gate{width:min(520px,calc(100% - 36px));margin:70px auto}.secure-gate h1{margin:0 0 12px;font-size:42px}.secure-gate form{display:grid;gap:12px;margin-top:24px}.secure-tools{display:flex;align-items:center;justify-content:space-between;gap:18px;margin-bottom:18px;padding:16px 18px;border:1px solid var(--line);border-radius:14px;background:#f8efe3}.secure-tools p{margin:0;color:var(--muted);font-size:12px}.generated-link{display:block;margin:0 0 20px;padding:14px;border:1px solid #86a374;border-radius:12px;color:#355229;background:#eef6e9;font-size:12px;overflow-wrap:anywhere}
.actions form{margin:0}
.admin-subnav{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:24px}.promo-form{display:grid;gap:22px}.promo-fields{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}.promo-fields .wide{grid-column:span 2}.field textarea{width:100%;min-height:112px;resize:vertical;padding:12px 14px;border:1px solid var(--line);border-radius:10px;color:var(--espresso);background:#fffdf9;font:inherit;font-size:14px;outline:none}.field textarea:focus{border-color:#a9794e;box-shadow:0 0 0 3px #d9ae7b29}.promo-actions{display:flex;flex-wrap:wrap;gap:10px}.promo-note{padding:14px;border-radius:12px;color:#665344;background:#fff4df;font-size:12px;line-height:1.55}.audience-count{margin:0;font-family:Fraunces,serif;font-size:28px}.status-pill{display:inline-flex;padding:5px 9px;border-radius:99px;background:#eee4d7;font-size:10px;font-weight:700;text-transform:uppercase}.status-pill.sent{color:#31562f;background:#e6f1e3}.status-pill.partial{color:#842f25;background:#fff1ec}.status-pill.scheduled,.status-pill.processing{color:#705122;background:#fff1d6}
.staff-detail{margin-top:42px}.detail-access{max-width:520px}.detail-access form{display:flex;gap:10px;margin-top:16px}.detail-access .key-input{flex:1}.customer-info-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:24px}.customer-info{padding:16px;border:1px solid var(--line);border-radius:14px;background:var(--paper)}.customer-info span{display:block;margin-bottom:6px;color:var(--muted);font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.08em}.customer-info strong{font-size:14px;overflow-wrap:anywhere}.filter-panel{margin-bottom:20px}.filter-grid{display:grid;grid-template-columns:minmax(240px,2fr) minmax(170px,1fr) minmax(150px,1fr) minmax(150px,1fr) auto;gap:12px;align-items:end}.filter-grid .field{grid-column:auto}.filter-grid .btn{min-height:47px}.filter-result{min-height:18px;margin:10px 0 0;color:var(--muted);font-size:12px}
@media(max-width:900px){.nav{grid-template-columns:1fr auto}.nav nav{display:none}.landing{grid-template-columns:1fr}.hero{min-height:560px}.register-side{padding:55px 24px}.menu-grid{grid-template-columns:1fr 1fr}.loyalty-body,.scan-layout,.admin-tools{grid-template-columns:1fr}.summary-grid{grid-template-columns:1fr 1fr}}
@media(max-width:900px){.filter-grid{grid-template-columns:1fr 1fr}.customer-info-grid{grid-template-columns:1fr 1fr}}
@media(max-width:900px){.promo-fields{grid-template-columns:1fr 1fr}}
@media(max-width:560px){.nav{height:66px;padding:0 16px;grid-template-columns:1fr auto auto}.nav nav{gap:14px}.nav nav a{font-size:12px}.nav-logout{min-height:38px;padding:8px}.nav-cta{padding:9px 12px}.hero{min-height:500px;padding:32px 20px}.hero h1{font-size:51px}.benefits{display:grid;gap:10px}.form-grid{grid-template-columns:1fr}.field{grid-column:1/-1}.menu-grid{grid-template-columns:1fr}.section{padding-top:46px}.loyalty-wrap{margin-top:28px}.loyalty-top,.loyalty-body,.actions{padding-left:20px;padding-right:20px}.loyalty-body h1{font-size:34px}.stamps{gap:7px}.summary-grid,.customer-info-grid,.filter-grid{grid-template-columns:1fr}.detail-access form{display:grid}.history-head{display:block}.history-head>p{margin-top:8px}}
@media(max-width:560px){.promo-fields{grid-template-columns:1fr}.promo-fields .wide{grid-column:auto}.promo-actions .btn{width:100%}}
'''

CSS += r'''
.staff-nav{display:flex!important;gap:10px!important;overflow-x:auto;scrollbar-width:thin;white-space:nowrap}
.staff-nav a{padding:8px 11px;border:1px solid var(--line);border-radius:999px;background:var(--paper)}
.nav:has(.nav-logout:not([hidden])) .nav-cta{display:none}.nav-logout{justify-self:end;border:1px solid var(--line);color:var(--espresso);background:transparent;cursor:pointer}
.analytics-grid .summary-card{min-width:0}
.metric-bar{height:5px;border-radius:9px;background:var(--latte)}
@media(max-width:900px){.summary-grid.analytics-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.staff-nav{grid-column:1/-1;order:3;padding:6px 0}.nav{height:auto;min-height:66px;grid-template-columns:1fr auto;grid-template-rows:auto auto}.nav-cta{display:none}}
[hidden]{display:none!important}
'''

CSS += r'''
.purchase-layout{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(340px,.85fr);gap:20px;align-items:start}.purchase-catalog{display:grid;gap:12px}.purchase-line{display:grid;grid-template-columns:minmax(0,1fr) 80px auto;gap:10px;align-items:end;padding:14px;border:1px solid var(--line);border-radius:14px;background:#fff}.purchase-line .field{min-width:0}.purchase-line .line-total{padding:12px 0;text-align:right;font-variant-numeric:tabular-nums;font-weight:800}.purchase-add{display:flex;justify-content:flex-end;margin-top:10px}.purchase-cart{position:sticky;top:90px}.cart-lines{display:grid;gap:8px;margin:16px 0}.cart-line{display:grid;grid-template-columns:minmax(0,1fr) 56px auto auto;gap:8px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line);font-size:13px}.cart-line small{display:block;color:var(--muted);font-size:11px}.cart-line strong{font-variant-numeric:tabular-nums;white-space:nowrap}.cart-line button{padding:5px 8px;min-height:0}.purchase-total{display:flex;justify-content:space-between;gap:12px;margin-top:16px;padding-top:16px;border-top:2px solid var(--espresso);font-size:17px}.purchase-total strong{font-size:24px;font-variant-numeric:tabular-nums}.purchase-meta{display:grid;grid-template-columns:1fr 1fr;gap:12px}.purchase-meta .full{grid-column:1/-1}.stamp-rule{margin:14px 0;padding:12px 14px;border-radius:12px;color:#23416d;background:#edf4ff;font-size:12px;line-height:1.45}.stamp-rule.qualifies{color:#235829;background:#eaf5e8}.purchase-actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:16px}.purchase-history{margin-top:28px}.purchase-history table td{vertical-align:top}.purchase-layout>.panel{min-width:0}.cart-quantity{width:100%;min-width:0;border:1px solid var(--line);border-radius:8px;padding:7px;font:inherit}.purchase-entry .history-head h2{font-size:28px;margin:0}.purchase-detail{white-space:pre-line}.purchase-history td button+button{margin-left:4px}.purchase-detail{color:var(--muted);font-size:11px}.purchase-status{display:inline-flex;padding:4px 8px;border-radius:99px;background:#edf0f5;font-size:10px;font-weight:700;text-transform:uppercase}.purchase-status.completed{color:#235829;background:#eaf5e8}.purchase-status.voided{color:#842f25;background:#fff0ed}.purchase-status.corrected{color:#705122;background:#fff1d6}.purchase-error{margin-top:14px}.customer-purchase-summary{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}.customer-purchase-summary span{padding:8px 10px;border-radius:9px;color:#dbe7ff;background:#ffffff12;font-size:11px}.customer-purchase-summary strong{display:block;color:#fff;font-size:18px}.purchase-edit-banner{margin-bottom:16px;padding:14px 16px;border:2px solid #c6975d;border-radius:14px;color:#60451f;background:#fff4df;font-size:13px}.purchase-edit-banner strong{display:block;margin-bottom:4px}
@media(max-width:900px){.purchase-layout{grid-template-columns:1fr}.purchase-cart{position:static}.purchase-line{grid-template-columns:1fr 1fr}.purchase-line .line-total{padding:8px 0;text-align:left}.purchase-line .remove-line{grid-column:1/-1;justify-self:start}}
@media(max-width:560px){.cart-line{grid-template-columns:65px 1fr auto}.cart-line>span:first-child{grid-column:1/-1}.purchase-meta{grid-template-columns:1fr}.purchase-meta .full{grid-column:auto}.purchase-line{grid-template-columns:1fr}.purchase-actions .btn{width:100%}.customer-purchase-summary{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}.customer-purchase-summary span{text-align:center;padding:8px 4px}}
'''

# Kafenika's visual language is intentionally kept as a small override layer so
# the existing staff interactions and responsive layout remain unchanged.
CSS += r'''
:root{--espresso:#101116;--coffee:#0057d9;--latte:#ffd200;--cream:#fffef8;--paper:#ffffff;--olive:#0057d9;--line:#d8dce5;--muted:#5f6673;--danger:#cf202d}
body{background:var(--cream);color:var(--espresso)}
h1,h2,h3,.cashier-alert strong,.secure-gate h1{font-family:"DM Sans",system-ui,sans-serif;font-weight:800;letter-spacing:-.045em}
.hero h1{font-family:"DM Sans",system-ui,sans-serif;font-weight:900;letter-spacing:-.055em;line-height:1.03}
.step:before{display:none}
.site-footer{display:flex;flex-wrap:wrap;justify-content:center;gap:16px;padding:24px;background:#071b45;color:#fff;font-size:13px}.site-footer a{color:#fff;text-decoration:underline}
.customer-history{margin-top:20px}.customer-history ul{padding-left:20px}.customer-history li{margin-bottom:8px}.customer-promotion{margin:20px 0;color:#101116;background:#fff1a6;padding:14px;border-radius:12px}.customer-promotion h2{font-size:20px;margin:3px 0;color:#101116}

.nav{background:#fffef8ed;border-bottom-color:#0057d91c}
.logo{gap:9px;color:var(--espresso);font-family:"DM Sans",system-ui,sans-serif;font-weight:800;letter-spacing:-.03em}
.brand-logo{display:block;width:55px;height:55px;object-fit:contain}
.brand-name{display:inline;font-size:14px;font-weight:800;line-height:1.1;max-width:100px}
.bean{display:none}
.nav nav a{color:#263247;border-color:#d8dce5;background:#fff}
.nav-cta,.btn{color:#fff;background:#0057d9;border-radius:8px}
.nav-cta:hover,.btn:hover{background:#0046ad}
.btn.gold{color:#101116;background:#ffd200}
.btn.secondary{color:#101116;border-color:#cfd5e1;background:#fff}
.hero{background-color:#071c4c}
.hero:after{background:linear-gradient(180deg,#001b4a18 10%,#03122dcc 100%)}
.kicker{color:#ed1c24}
.hero .kicker{color:#ffd200}
.register-side{background:#fffef8}
.step{color:#0057d9}.step:before{border-color:#ffd200}
.field input:focus,.field select:focus,.key-input:focus,.field textarea:focus{border-color:#0057d9;box-shadow:0 0 0 3px #0057d926}
.menu-card{border-radius:14px;box-shadow:0 10px 30px #14244d0d}
.menu-card .icon{background:#fff1a6;color:#0057d9}
.menu-card .price{color:#ed1c24}
.tag{color:#0057d9;background:#e8f0ff}
.loyalty-card{background:#071b45;box-shadow:0 26px 80px #071b4533}
.loyalty-top .logo{color:#fff}.customer-id{color:#ffd200}
.stamps{gap:10px;margin:26px 0}
.stamp{min-width:0;padding:9%;border:1px dashed #5f7397;border-radius:14px;color:#8eafea;background:#142952}
.stamp img{width:100%;height:100%;object-fit:contain;display:block;min-width:0;min-height:0}
.stamp.filled{border:2px solid #f6efdd;color:#101116;background:#fffaf0}
.stamp.reward-slot{border:2px solid #ffd200;background:#182c52}
.stamp.reward-slot.filled{background:#ffd200;border-color:#ffd200;padding:5%}
.scan-layout .stamp{background:#0a2049}.scan-layout .stamp.filled{background:#fffaf0;border-color:#0057d9}.scan-layout .stamp.reward-slot.filled{background:#ffd200;border-color:#ffd200}
.demo-notice{padding:12px 14px;background:#fff1a6;border:1px solid #f0d04b;border-radius:10px;color:#14244d;font-size:13px;font-weight:700}
.reward-box strong{color:#ffd200}
.cashier-alert{border-color:#ffd200;background:#fff9dc}.cashier-alert.birthday{border-color:#ed1c24;background:#fff0f1}.cashier-alert.reward{border-color:#0057d9;background:#edf4ff}
.movement,.movement-cell{color:#0057d9}.movement{background:#e8f0ff}
.panel,.summary-card,.customer-info{box-shadow:0 8px 24px #14244d08}
.generated-link{border-color:#75ae6d;color:#276221;background:#eef9eb}
.consent{display:flex;align-items:flex-start;gap:9px;color:#515a68;font-size:11px;line-height:1.45}
.consent input{flex:0 0 auto;width:16px;height:16px;margin:0;accent-color:#0057d9}
.consent a{color:#0057d9;font-weight:700}
.menu-page{max-width:1220px}
.menu-heading{display:flex;justify-content:space-between;align-items:end;gap:24px;margin-bottom:28px}
.menu-heading h1{margin:0;font-family:"DM Sans",system-ui,sans-serif;font-size:clamp(38px,5vw,64px);font-weight:900;line-height:1;letter-spacing:-.055em;color:#0057d9}
.menu-heading p{margin:0;color:#5f6673;font-size:14px}
.menu-layout{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(0,1fr);gap:22px;align-items:start}
.menu-sidebar{display:grid;gap:22px;min-width:0}
.menu-panel,.pastry-panel{min-width:0;padding:26px;border:1px solid #d8dce5;border-radius:20px;background:#fff;box-shadow:0 8px 26px #071b4508}
.menu-panel-header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px}
.menu-panel-header h2{margin:0;background:#ffd200;color:#0057d9;padding:9px 19px;border-radius:40px;font-size:23px;font-weight:900;letter-spacing:-.035em;text-transform:uppercase;line-height:1.2}
.menu-panel-header p{margin:0;color:#5f6673;font-size:13px;font-weight:600;text-align:right}
.menu-drinks{display:grid}
.menu-price-card{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:16px;min-height:68px;padding:12px 0;border-bottom:1px solid #e4e8ef}
.menu-price-card:last-child{border-bottom:0;padding-bottom:0}
.menu-price-card h3{margin:0;line-height:1.15;font-family:"DM Sans",system-ui,sans-serif;font-size:clamp(16px,1.6vw,21px);font-weight:900;letter-spacing:-.035em;color:#071b45}
.price-grid{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px}
.menu-price{display:flex;align-items:center;gap:9px;padding:9px 11px;background:#f3f6fc;border:1px solid #e0e7f2;border-radius:9px;white-space:nowrap;color:#071b45}
.menu-price span{font-size:11px;font-weight:700}
.menu-price strong,.pastry-panel strong{font-size:19px;font-weight:900;color:#cf202d;font-variant-numeric:tabular-nums;letter-spacing:-.035em}
.pastry-panel ul,.menu-extra-list{list-style:none;margin:0;padding:0}
.pastry-panel li{display:flex;justify-content:space-between;align-items:center;gap:14px;padding:12px 0;border-bottom:1px solid #e4e8ef;color:#071b45;font-size:16px;font-weight:750}
.pastry-panel li:last-child{border-bottom:0;padding-bottom:0}
.menu-extras{padding:22px 26px;background:#071b45;color:#fff;border-radius:20px}
.menu-extras h2{margin:0 0 15px;font-size:24px;letter-spacing:-.035em;color:#ffd200}
.menu-extra-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.menu-extra-list li{display:flex;flex-direction:column;gap:5px;padding:12px;border:1px solid #ffffff25;border-radius:10px;background:#ffffff09;font-size:13px;font-weight:600}
.menu-extra-list strong{color:#ffd200;font-size:20px;font-weight:900;font-variant-numeric:tabular-nums}
.menu-original{margin-top:22px;padding:17px 20px;border:1px solid #d8dce5;border-radius:12px;background:#fff;font-size:14px;color:#071b45}
.menu-original summary{cursor:pointer;font-weight:700}
.menu-reference{margin:18px auto 0;max-width:520px}
.menu-reference img{display:block;width:100%;height:auto;border-radius:8px}
.menu-reference figcaption{margin-top:10px;text-align:center;color:var(--muted);font-size:12px}
.customer-qr{display:block;width:min(100%,150px);margin:20px auto 0;padding:8px;border-radius:8px;background:#fff}
.loyalty-top .brand-logo{width:40px;height:40px;vertical-align:middle;margin-right:8px}
.loyalty-top .logo{align-items:center}
@media(max-width:560px){.brand-logo{width:42px;height:42px}.logo{min-width:40px}.nav-cta{font-size:11px}.staff-nav{display:grid!important;grid-template-columns:repeat(3,minmax(0,1fr));gap:5px!important;white-space:normal;overflow:visible}.staff-nav a{text-align:center;padding:7px 5px;font-size:11px}.hero h1{font-size:46px}}
@media(max-width:920px){.menu-layout{grid-template-columns:1fr}.menu-sidebar{grid-template-columns:repeat(2,minmax(0,1fr));align-items:start}}
@media(max-width:560px){.menu-heading{display:block;margin-bottom:22px}.menu-heading p{margin-top:10px}.menu-sidebar{grid-template-columns:1fr;gap:16px}.menu-layout{gap:16px}.menu-panel,.pastry-panel,.menu-extras{padding:18px;border-radius:16px}.menu-panel-header h2{font-size:19px;padding:8px 13px}.menu-panel-header p{font-size:12px}.menu-price-card{grid-template-columns:1fr;gap:7px;padding:13px 0;min-height:0}.menu-price-card h3{font-size:18px}.price-grid{justify-content:flex-start}.menu-price{padding:7px 10px}.menu-price strong{font-size:18px}}
'''


def enrollment_page(*, cafe_name: str, cafe_city: str, base_url: str, assets: dict[str, str],
                    error: str = "", values: dict[str, str] | None = None,
                    demo: bool = False, form_csrf: str = "", minimum_cents: int = 15000) -> str:
    values = values or {}
    def value(name: str) -> str: return _safe(values.get(name, ""))
    def checked(name: str) -> str: return " checked" if values.get(name) == "yes" else ""
    error_html = f'<div class="error full" role="alert">{_safe(error)}</div>' if error else ""
    form_action = base_url.rstrip("/") + ("/demo/onboarding" if demo else "/api/customers")
    demo_notice = '<p class="demo-notice">Modo demostración · usa datos de prueba.</p>' if demo else ""
    csrf_field = f'<input type="hidden" name="form_csrf" value="{_safe(form_csrf)}">' if demo else ""
    selected_drink = values.get("favorite_drink", "")
    drink_options = "".join(f'<option value="{_safe(drink)}"{" selected" if selected_drink == drink else ""}>{_safe(drink)}</option>' for drink, *_ in MENU_ITEMS)
    minimum_label = f"${int(minimum_cents) / 100:,.0f} MXN"
    body = f'''<main class="landing"><section class="hero"><div class="hero-copy"><p class="kicker">Coffee Rehab · {_safe(cafe_city)}</p><h1>Tu café. Tu tarjeta. Tu Kafenika.</h1><p>Regístrate para llevar tu tarjeta digital de sellos en Apple Wallet o Google Wallet y disfrutar el programa de Kafenika.</p><div class="benefits"><span>Registro gratis</span><span>10 sellos = 1 bebida</span><span>1 sello por ticket de {minimum_label} o más</span><span>Bebida de cumpleaños</span></div></div></section>
    <section class="register-side" id="registro"><div class="register-card"><span class="step">Tu tarjeta digital</span><h2>Empieza con tu primer sorbo.</h2><p class="intro">Crea tu cuenta en menos de un minuto. Te daremos una tarjeta personal para guardar en Apple Wallet o Google Wallet.</p>
    {demo_notice}<form class="form-grid" method="post" action="{_safe(form_action)}">{csrf_field}<div class="field full"><label for="name">Nombre completo</label><input id="name" name="name" value="{value('name')}" maxlength="80" autocomplete="name" required placeholder="¿Cómo te llamas?"></div><div class="field"><label for="phone">Teléfono</label><input id="phone" name="phone" type="tel" value="{value('phone')}" maxlength="30" autocomplete="tel" required placeholder="55 1234 5678"></div><div class="field"><label for="email">Correo</label><input id="email" name="email" type="email" value="{value('email')}" maxlength="254" autocomplete="email" required placeholder="tu@correo.com"></div><div class="field"><label for="birth_date">Cumpleaños <span class="optional">Opcional</span></label><input id="birth_date" name="birth_date" type="date" value="{value('birth_date')}" autocomplete="bday"></div><div class="field"><label for="favorite_drink">Bebida favorita <span class="optional">Opcional</span></label><select id="favorite_drink" name="favorite_drink"><option value="">Aún no sé</option>{drink_options}</select></div>{error_html}<label class="consent full"><input type="checkbox" name="consent" value="yes" required{checked('consent')}> <span>Acepto el <a href="{_safe(base_url.rstrip('/'))}/privacidad">aviso de privacidad</a> y el uso de mis datos para operar mi tarjeta Kafenika.</span></label><label class="consent full"><input type="checkbox" name="promotions_consent" value="yes"{checked('promotions_consent')}> <span>Quiero recibir promociones y novedades de Kafenika (opcional).</span></label><button class="btn full" type="submit">Crear mi tarjeta <span aria-hidden="true">→</span></button><p class="terms full">Tu nombre, correo y teléfono se usan para administrar tu tarjeta. Nunca se incluyen en el QR.</p></form></div></section></main>'''
    return _shell(f"{cafe_name} · Club de recompensas", cafe_name, base_url, body, hero=assets["hero"])


def menu_page(cafe_name: str, base_url: str) -> str:
    base = _safe(base_url.rstrip("/"))
    cards = []
    for name, *prices in MENU_ITEMS:
        available_prices = "".join(
            f'<span class="menu-price"><span>{size}</span><strong>${price}</strong></span>'
            for size, price in zip(("Grande", "Mediano", "Chico"), prices)
            if price is not None
        )
        cards.append(f'<article class="menu-price-card"><h3>{_safe(name)}</h3><div class="price-grid">{available_prices}</div></article>')
    pastries = "".join(f'<li><span>{_safe(name)}</span><strong>{_safe(price)}</strong></li>' for name, price in PANECITOS)
    extras = "".join(f'<li><span>{_safe(name)}</span><strong>+${price}</strong></li>' for name, price in EXTRAS)
    body = f'''<main class="section menu-page">
    <header class="menu-heading"><h1>El menú Kafenika</h1><p>Precios en pesos mexicanos (MXN)</p></header>
    <div class="menu-layout">
      <section class="menu-panel" aria-labelledby="coffee-menu-title">
        <header class="menu-panel-header"><h2 id="coffee-menu-title">Con café</h2><p>¿Frío o caliente?</p></header>
        <div class="menu-drinks">{"".join(cards)}</div>
      </section>
      <div class="menu-sidebar">
        <section class="pastry-panel" aria-labelledby="pastry-title">
          <header class="menu-panel-header"><h2 id="pastry-title">Panecitos</h2></header>
          <ul>{pastries}</ul>
        </section>
        <section class="menu-extras" aria-labelledby="extras-title">
          <h2 id="extras-title">Extras</h2>
          <ul class="menu-extra-list">{extras}</ul>
        </section>
      </div>
    </div>
    <details class="menu-original"><summary>Ver carta original</summary><figure class="menu-reference"><img src="{base}/assets/kafenika/menu.jpeg" alt="Menú oficial Kafenika" loading="lazy"><figcaption>Precios en pesos mexicanos</figcaption></figure></details>
    </main>'''
    return _shell(f"Menú · {cafe_name}", cafe_name, base_url, body)


def brand_stamps(data: dict, base_url: str) -> tuple[int, str]:
    count = WalletPassService.displayed_stamps(data["stamps"], data["rewards_available"], data["birthday_rewards_available"])
    base = _safe(base_url.rstrip("/"))
    stamps = []
    for number in range(1, REWARD_TARGET + 1):
        earned = number <= count
        last = number == REWARD_TARGET
        kind = "dog" if last else "mask"
        state = "earned" if earned else "empty"
        label = "Recompensa" if last else f"Sello {number}"
        status = "completado" if earned else "pendiente"
        stamps.append(f'<span class="stamp{" filled" if earned else ""}{" reward-slot" if last else ""}" role="img" aria-label="{label}, {status}"><img src="{base}/assets/kafenika/{kind}-{state}.png" alt=""></span>')
    return count, "".join(stamps)


def customer_page(customer: dict, cafe_name: str, base_url: str, wallet_href: str,
                  google_wallet_href: str = "", history: list[dict] | None = None) -> str:
    data = customer_summary(customer)
    stamp_count, stamps = brand_stamps(data, base_url)
    note = ("¡Tienes una bebida gratis lista para canjear!" if data["rewards_available"] else
            f'Te faltan {REWARD_TARGET - data["stamps"]} sellos para tu próxima bebida gratis.')
    if data["status"] == "blocked":
        note = "Tu tarjeta está temporalmente bloqueada. Comunícate con el personal de Kafenika."
    greeting = "Hola"
    qr_href = _safe(wallet_href.replace("/wallet/", "/customer/") + "/qr.svg")
    google_action = (
        f'<a class="wallet-action google-wallet-button" href="{_safe(google_wallet_href)}" '
        'aria-label="Agregar a Google Wallet">'
        f'<img src="{_safe(base_url.rstrip("/"))}/assets/google-wallet/add-badge-es-419-v1.png" '
        'alt="Agregar a Google Wallet"></a>'
    ) if google_wallet_href else ""
    promotion = ""
    if customer.get("promotion_id") and data["status"] == "active":
        try:
            ends = datetime.fromisoformat(str(customer.get("promotion_ends_at", "")))
            if ends > datetime.now(timezone.utc):
                promotion = f'<section class="customer-promotion"><h2>{_safe(customer.get("promotion_title", "Promoción"))}</h2><p>{_safe(customer.get("promotion_discount", ""))}</p><p>{_safe(customer.get("promotion_body", ""))}</p><small>Válida hasta {_safe(ends.astimezone(ZoneInfo("America/Mexico_City")).strftime("%d/%m/%Y %H:%M"))} CDMX</small></section>'
        except (ValueError, TypeError):
            pass
    history_rows = []
    for movement in history or []:
        label = {"stamp": "Sello registrado", "redeem": "Canje de bebida", "birthday_reward": "Regalo de cumpleaños",
                 "purchase": "Visita registrada", "purchase_voided": "Ticket anulado",
                 "purchase_corrected": "Ticket corregido"}.get(movement.get("action"))
        if label:
            try:
                when = datetime.fromisoformat(str(movement.get("created_at", ""))).astimezone(ZoneInfo("America/Mexico_City")).strftime("%d/%m/%Y %H:%M")
            except (ValueError, TypeError):
                when = "Fecha no disponible"
            history_rows.append(f'<li>{_safe(when)} · {_safe(label)}</li>')
    history_html = f'<section class="panel customer-history"><h2>Movimientos recientes</h2>{"<ul>" + "".join(history_rows) + "</ul>" if history_rows else "<p>Los movimientos de tu tarjeta aparecerán aquí.</p>"}</section>'
    visit_count = data.get("visits_registered", data.get("lifetime_stamps", 0))
    qualifying = data.get("qualifying_purchases", 0)
    spend = int(data.get("total_spend_cents", 0) or 0) / 100
    purchase_summary = f'<div class="customer-purchase-summary"><span><strong>{_safe(visit_count)}</strong> visitas</span><span><strong>{_safe(qualifying)}</strong> calificadas</span><span><strong>${spend:,.0f}</strong> acumulados</span></div>'
    body = f'''<main class="loyalty-wrap"><article class="loyalty-card"><div class="loyalty-top"><span class="logo"><img class="brand-logo" src="{_safe(base_url.rstrip('/'))}/assets/kafenika/logo@3x.png" alt="Kafenika Coffee Rehab">{_safe(cafe_name)}</span><span class="customer-id">{"DEMO · " if data.get("demo") else "CLUB · "}KC-{_safe(data["customer_number"])}</span></div><div class="loyalty-body"><div><p class="kicker">Tarjeta de recompensas</p><h1>{_safe(greeting)}, {_safe(data["name"].split()[0])}!</h1><p>{_safe(note)}</p>{promotion}{purchase_summary}<div class="stamps" aria-label="{stamp_count} de {REWARD_TARGET} sellos">{stamps}</div><p class="fine" style="color:#d8c8bb">Guarda esta tarjeta en tu Wallet. Si necesitas recuperar el acceso, solicítalo al personal de Kafenika. Síguenos en <a href="https://www.instagram.com/kafenika.mx/" target="_blank" rel="noopener noreferrer" style="color:#ffd200">@kafenika.mx</a>.</p></div><aside class="reward-box"><strong>{data["rewards_available"]}</strong><span>Bebidas gratis</span><img class="customer-qr" src="{qr_href}" alt="Código QR de tu tarjeta Kafenika" loading="lazy"></aside></div><div class="actions"><a class="wallet-action btn gold" href="{_safe(wallet_href)}/kafenika.pkpass">Agregar a Apple Wallet</a>{google_action}<a class="btn secondary" href="{_safe(base_url.rstrip('/'))}/menu">Ver el menú</a></div></article>{history_html}</main>'''
    return _shell(f"Mi tarjeta · {cafe_name}", cafe_name, base_url, body)


def public_scan_page(customer: dict, cafe_name: str, base_url: str) -> str:
    data = customer_summary(customer)
    first_name = str(data["name"]).split()[0]
    stamp_count, stamps = brand_stamps(data, base_url)
    reward_note = ("Ya tienes una bebida gratis. Pide al personal que te ayude a canjearla."
                   if data["rewards_available"] else
                   f'Te faltan {REWARD_TARGET - data["stamps"]} sellos para tu próxima bebida gratis.')
    body = f'''<main class="loyalty-wrap"><article class="loyalty-card"><div class="loyalty-top"><span class="logo"><span class="bean">◒</span>{_safe(cafe_name)}</span><span class="customer-id">Tu QR permanente</span></div><div class="loyalty-body"><div><p class="kicker">Tu historia con nosotros</p><h1>Hola, {_safe(first_name)}.</h1><p>{_safe(reward_note)}</p><div class="stamps" aria-label="{stamp_count} de {REWARD_TARGET} sellos">{stamps}</div><p class="fine" style="color:#d8c8bb">Este QR es tu identificador único y seguirá siendo el mismo después de cada compra o canje.</p></div><aside class="reward-box"><strong>{data.get("visits_registered", data["lifetime_stamps"])}</strong><span>Visitas registradas</span><strong style="font-size:42px;margin-top:18px">{data["rewards_available"]}</strong><span>Bebidas gratis</span></aside></div><div class="actions"><a class="btn gold" href="{_safe(base_url.rstrip('/'))}/menu">Ver el menú</a><a class="btn secondary" href="{_safe(base_url.rstrip('/'))}/staff/customers/{_safe(data['customer_number'])}/scan">Acceso del personal</a></div></article></main>'''
    return _shell(f"Mi progreso · {cafe_name}", cafe_name, base_url, body)


def scan_page(customer: dict, cafe_name: str, base_url: str, scan_token: str, message: str = "", *, minimum_cents: int = 15000) -> str:
    from .purchase_templates import purchase_panel, purchase_history_panel, purchase_script
    data = customer_summary(customer)
    stamp_count, stamps = brand_stamps(data, base_url)
    event_id = _safe(secrets.token_urlsafe(18)); message_html = f'<div class="success-banner">{_safe(message)}</div>' if message else ""
    disabled = " disabled" if not data["rewards_available"] else ""
    birthday_note = " Incluye una bebida de cumpleaños 🎂." if data["birthday_rewards_available"] else ""
    first_name = str(data["name"]).split()[0]
    birthday_today = is_birthday_on(str(data.get("birth_date", "")), cafe_today())
    if birthday_today and data["birthday_rewards_available"]:
        cashier_alert = f'''<div class="cashier-alert birthday" role="alert"><span class="alert-icon" aria-hidden="true">🎂</span><div><strong>¡Hoy es cumpleaños de {_safe(first_name)}!</strong><p>Felicítale y ofrécele su bebida gratis de cumpleaños antes de cobrar.</p></div></div>'''
    elif birthday_today:
        cashier_alert = f'''<div class="cashier-alert birthday" role="alert"><span class="alert-icon" aria-hidden="true">🎂</span><div><strong>¡Hoy es cumpleaños de {_safe(first_name)}!</strong><p>Felicítale de parte de todo el equipo de {_safe(cafe_name)}.</p></div></div>'''
    elif data["birthday_rewards_available"]:
        cashier_alert = '''<div class="cashier-alert birthday" role="alert"><span class="alert-icon" aria-hidden="true">🎁</span><div><strong>Bebida de cumpleaños pendiente</strong><p>Este cliente todavía puede canjear su regalo de cumpleaños. Ofrécele usarlo en esta compra.</p></div></div>'''
    elif data["rewards_available"]:
        quantity = int(data["rewards_available"])
        label = "una bebida gratis" if quantity == 1 else f"{quantity} bebidas gratis"
        cashier_alert = f'''<div class="cashier-alert reward" role="alert"><span class="alert-icon" aria-hidden="true">☕</span><div><strong>Tiene {_safe(label)} disponible</strong><p>Antes de cobrar, pregúntale si desea canjear una recompensa en esta compra.</p></div></div>'''
    else:
        cashier_alert = ""
    base = base_url.rstrip("/")
    body = f'''<main class="section"><div class="section-head"><div><p class="kicker" style="color:var(--coffee)">Terminal de barra</p><h1>{_safe(data["name"])}</h1></div><p>Cliente KC-{_safe(data["customer_number"])} · <span id="customer-visit-label">{data["visits_registered"]}</span> visitas registradas</p></div>{message_html}{cashier_alert}<div class="purchase-layout">{purchase_panel(minimum_cents, cafe_today())}<aside class="panel" id="purchase-reward-panel"><h2 id="stamps-value">{stamp_count} de 10 sellos</h2><div class="stamps" id="purchase-stamps">{stamps}</div><p id="purchase-rewards">{data["rewards_available"]} bebida(s) gratis disponible(s).{_safe(birthday_note)}</p><div class="scan-actions"><form method="post" action="{_safe(base)}/api/scan/{_safe(data['customer_number'])}/{_safe(scan_token)}/redeem"><input type="hidden" name="event_id" value="{event_id}-redeem"><input type="hidden" name="csrf_token" id="redeem-csrf"><input type="hidden" name="staff_key" value=""><button class="btn secondary" id="redeem-button" type="submit"{disabled}>Canjear bebida gratis</button></form></div><p class="fine">El QR permanece asociado a este cliente.</p></aside></div>{purchase_history_panel()}<section class="staff-detail"><div class="history-head"><div><p class="kicker" style="color:var(--coffee)">Expediente del cliente</p><h2>Información e historial</h2></div><p>Los datos personales sólo se muestran al personal autorizado.</p></div><div class="detail-access panel" id="detail-access"><h3>Validar acceso</h3><p>Ingresa la clave del personal para consultar el contacto y los movimientos de este cliente.</p><form id="detail-access-form"><input class="key-input" id="detail-key" type="password" required autocomplete="current-password" placeholder="Clave del personal"><button class="btn" type="submit">Ver expediente</button></form><div class="error" id="detail-error" hidden></div></div><div id="customer-details" hidden><div class="secure-tools"><p>Si el cliente necesita volver a descargar su pase, genera un acceso nuevo. Su QR, saldos e historial se conservan.</p><button class="btn secondary" id="regenerate-links" type="button">Generar nuevo pase</button></div><a class="generated-link" id="generated-customer-link" hidden target="_blank" rel="noreferrer">Abrir nuevo enlace de descarga</a><div class="error" id="regenerate-error" hidden></div><div class="customer-info-grid"><div class="customer-info"><span>Teléfono</span><strong id="detail-phone">—</strong></div><div class="customer-info"><span>Correo</span><strong id="detail-email">—</strong></div><div class="customer-info"><span>Cumpleaños</span><strong id="detail-birth-date">—</strong></div><div class="customer-info"><span>Bebida favorita</span><strong id="detail-favorite-drink">—</strong></div></div><div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Movimiento</th><th>Balance anterior</th><th>Nuevo balance</th></tr></thead><tbody id="customer-activity-rows"></tbody></table></div></div></section></main>'''
    body += f'''<section class="panel profile-editor" id="profile-editor"><h2>Editar datos del cliente</h2><p id="profile-status" class="notice"></p><form id="profile-form" class="form-grid"><div class="field"><label for="profile-name">Nombre</label><input id="profile-name" name="name" maxlength="80" required></div><div class="field"><label for="profile-phone">Teléfono</label><input id="profile-phone" name="phone" maxlength="30" required></div><div class="field"><label for="profile-email">Correo</label><input id="profile-email" name="email" type="email" maxlength="254" required></div><div class="field"><label for="profile-birth-date">Cumpleaños</label><input id="profile-birth-date" name="birth_date" type="date"></div><div class="field"><label for="profile-favorite">Bebida favorita</label><input id="profile-favorite" name="favorite_drink" maxlength="50"></div><label class="consent full"><input id="profile-promotions-consent" name="promotions_consent" type="checkbox" value="yes"><span>Autoriza promociones y novedades de Kafenika.</span></label><div class="promo-actions"><button class="btn" type="submit">Guardar cambios</button><button class="btn secondary" id="block-customer" type="button">Bloquear cliente</button><button class="btn secondary" id="reactivate-customer" type="button">Reactivar cliente</button></div><div id="profile-error" class="error" hidden></div><div id="profile-success" class="success-banner" hidden></div></form></section>'''
    body = body.replace('</main><section class="panel profile-editor"', '<section class="panel profile-editor"') + '</main>'
    body = body.replace('</main>', '<div id="movement-error" class="error" hidden></div></main>')
    script = r'''<script nonce="__NONCE__">
const detailBase=__BASE__,detailNumber=__NUMBER__,currentScanUrl=__SCAN_URL__;let csrfToken='';
const detailElement=id=>document.getElementById(id);
const actionNames={stamp:'Compra con sello',visit:'Visita sin sello',purchase_correction:'Corrección de ticket',redeem:'Canje',birthday_reward:'Regalo de cumpleaños'};
function activityBalance(activity){return activity.previous_stamps===null?null:{before:`${activity.previous_stamps} sellos · ${activity.previous_rewards} premios`,after:`${activity.new_stamps} sellos · ${activity.new_rewards} premios`}}
function renderCustomerActivity(activities){
  const rows=detailElement('customer-activity-rows');rows.replaceChildren();
  for(const activity of activities){
    const parsedDate=new Date(activity.created_at),movementBalance=activityBalance(activity);
    const values=[Number.isNaN(parsedDate.getTime())?activity.created_at:new Intl.DateTimeFormat('es-MX',{dateStyle:'medium',timeStyle:'short'}).format(parsedDate),actionNames[activity.action]||activity.action,movementBalance?movementBalance.before:'No disponible',movementBalance?movementBalance.after:'No disponible'];
    const row=document.createElement('tr');
    for(const [index,value] of values.entries()){const cell=document.createElement('td');cell.textContent=value;if(index===1)cell.className='movement-cell';if(!movementBalance&&index>=2)cell.className='legacy-balance';row.append(cell)}
    rows.append(row)
  }
  if(!rows.children.length){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=4;cell.textContent='Este cliente todavía no tiene movimientos registrados.';row.append(cell);rows.append(row)}
}
async function loadCustomerDetails(staffKey,silent=false){
  const response=await fetch(`${detailBase}/api/customers/${detailNumber}/details`,{credentials:'same-origin',cache:'no-store'}),data=await response.json();
  if(!response.ok){if(silent){return false}throw new Error(data.detail||'No se pudo consultar el expediente')}
  detailElement('detail-phone').textContent=data.customer.phone||'No registrado';detailElement('detail-email').textContent=data.customer.email||'No registrado';detailElement('detail-birth-date').textContent=data.customer.birth_date||'No registrada';detailElement('detail-favorite-drink').textContent=data.customer.favorite_drink||'No registrada';document.getElementById('profile-name').value=data.customer.name||'';document.getElementById('profile-phone').value=data.customer.phone||'';document.getElementById('profile-email').value=data.customer.email||'';document.getElementById('profile-birth-date').value=data.customer.birth_date||'';document.getElementById('profile-favorite').value=data.customer.favorite_drink||'';document.getElementById('profile-promotions-consent').checked=Boolean(data.customer.promotions_consent);window.profileTag=data.customer.updated_tag;document.getElementById('block-customer').hidden=data.customer.status==='blocked';document.getElementById('reactivate-customer').hidden=data.customer.status!=='blocked';document.querySelectorAll('.scan-actions button').forEach(button=>button.disabled=data.customer.status==='blocked'||(button.closest('form').action.endsWith('/redeem')&&Number(data.customer.rewards_available||0)<1));const statusEl=document.getElementById('profile-status');if(statusEl)statusEl.textContent=data.customer.status==='blocked'?'Cliente bloqueado: no puede registrar sellos ni canjear recompensas.':'';
  renderCustomerActivity(data.activity||[]);detailElement('detail-access').hidden=true;detailElement('customer-details').hidden=false;
  detailElement('redeem-csrf').value=csrfToken;
  return true
}
detailElement('detail-access-form').addEventListener('submit',async event=>{event.preventDefault();const error=detailElement('detail-error');error.hidden=true;try{const login=await fetch(`${detailBase}/api/staff/login`,{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({staff_key:detailElement('detail-key').value.trim()})});if(!login.ok)throw new Error('La clave del personal no es válida.');detailElement('detail-key').value='';const session=await fetch(`${detailBase}/api/staff/session`,{credentials:'same-origin'}),sessionData=await session.json();csrfToken=sessionData.csrf_token||'';await loadCustomerDetails('')}catch(reason){error.textContent=reason.message;error.hidden=false}});
detailElement('regenerate-links').addEventListener('click',async()=>{if(!window.confirm('Se generará un nuevo acceso de descarga; el QR y el historial no cambiarán. ¿Deseas continuar?'))return;const error=detailElement('regenerate-error'),link=detailElement('generated-customer-link');error.hidden=true;link.hidden=true;try{const response=await fetch(`${detailBase}/api/customers/${detailNumber}/regenerate-pass-access`,{method:'POST',headers:{'X-CSRF-Token':csrfToken},credentials:'same-origin',cache:'no-store'}),data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudo generar el nuevo pase');link.href=data.customer_url;link.hidden=false}catch(reason){error.textContent=reason.message;error.hidden=false}});
async function profileMutation(path,body){const response=await fetch(`${detailBase}/api/customers/${detailNumber}${path?path:'/profile'}`,{method:path? 'POST':'PATCH',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRF-Token':csrfToken,'If-Match':String(window.profileTag||'')},body:body?JSON.stringify(body):undefined});const data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudo actualizar el cliente');window.profileTag=data.customer?.updated_tag||window.profileTag;return data}
document.getElementById('profile-form').addEventListener('submit',async event=>{event.preventDefault();const error=document.getElementById('profile-error'),success=document.getElementById('profile-success');error.hidden=true;success.hidden=true;try{const payload=Object.fromEntries(new FormData(event.currentTarget));payload.promotions_consent=document.getElementById('profile-promotions-consent').checked;await profileMutation('',payload);await loadCustomerDetails('');success.textContent='Datos actualizados.';success.hidden=false}catch(reason){error.textContent=reason.message;error.hidden=false}});
for(const [id,path,label] of [['block-customer','/block','Cliente bloqueado.'],['reactivate-customer','/reactivate','Cliente reactivado.']])document.getElementById(id).addEventListener('click',async()=>{const error=document.getElementById('profile-error'),success=document.getElementById('profile-success');error.hidden=true;success.hidden=true;try{await profileMutation(path);await loadCustomerDetails('');success.textContent=label;success.hidden=false}catch(reason){error.textContent=reason.message;error.hidden=false}});
fetch(`${detailBase}/api/staff/session`,{credentials:'same-origin'}).then(response=>response.ok?response.json():null).then(session=>{if(session?.authenticated){csrfToken=session.csrf_token||'';loadCustomerDetails('')}}).catch(()=>{});
document.querySelectorAll('.scan-actions form').forEach(form=>form.addEventListener('submit',async event=>{event.preventDefault();const button=form.querySelector('button[type="submit"]'),error=document.getElementById('movement-error');error.hidden=true;if(button)button.disabled=true;try{const response=await fetch(form.action,{method:'POST',credentials:'same-origin',headers:{Accept:'application/json'},body:new FormData(form)});if(!response.ok){let data={};try{data=await response.json()}catch(reason){}throw new Error(data.detail||'No se pudo registrar el movimiento.')}window.location.assign(`${detailBase}/staff/customers/${detailNumber}/scan`)}catch(reason){error.textContent=reason.message;error.hidden=false;if(button)button.disabled=false}}));
</script>'''.replace("__NONCE__", _nonce()).replace("__BASE__", json.dumps(base)).replace("__NUMBER__", json.dumps(str(data["customer_number"]))).replace("__SCAN_URL__", json.dumps(f"{base}/scan/{data['customer_number']}/{scan_token}"))
    body += script + purchase_script(base, str(data["customer_number"]), scan_token, minimum_cents, cafe_today())
    return _shell(f"Escanear tarjeta · {cafe_name}", cafe_name, base_url, body)


def admin_page(cafe_name: str, base_url: str) -> str:
    base = base_url.rstrip("/")
    body = f'''<main class="section"><div class="section-head"><div><p class="kicker" style="color:var(--coffee)">Panel interno</p><h1>Clientes y recompensas</h1></div><p>Escanea una tarjeta o abre manualmente la terminal de un cliente.</p></div><section id="access" class="access panel"><h2>Acceso exclusivo del personal</h2><p>Los clientes no necesitan contraseña para registrarse ni para guardar su tarjeta.</p><form id="access-form"><input class="key-input" id="key" type="password" required autocomplete="current-password" placeholder="Clave del personal"><button class="btn">Entrar</button><div id="error" class="error" hidden></div></form></section><section id="dashboard" hidden><div class="admin-subnav"><a class="btn secondary" href="{_safe(base)}/consumos">Consumos</a><a class="btn secondary" href="{_safe(base)}/dashboard">Dashboard</a><a class="btn secondary" href="{_safe(base)}/operaciones">Operaciones</a><a class="btn secondary" href="{_safe(base)}/promociones">Promociones</a><a class="btn secondary" href="{_safe(base)}/demo/onboarding">Tarjeta de demostración</a></div><div class="summary-grid"><div class="summary-card"><strong id="total">0</strong><span>Clientes</span></div><div class="summary-card"><strong id="active">0</strong><span>Activos</span></div><div class="summary-card"><strong id="stamps">0</strong><span>Sellos históricos</span></div><div class="summary-card"><strong id="rewards">0</strong><span>Premios disponibles</span></div></div><div class="admin-tools"><section class="panel"><p class="kicker" style="color:var(--coffee)">Registro con QR</p><h2>Escanear una compra</h2><p>Apunta la cámara al QR del pase del cliente. Al reconocerlo abriremos su terminal para confirmar la compra.</p><div class="scanner-actions"><button class="btn" id="start-scanner" type="button">Abrir cámara</button><form class="lookup-form" id="lookup-form"><label class="sr-only" for="customer-id">Número de cliente</label><input class="key-input" id="customer-id" inputmode="numeric" maxlength="15" placeholder="KC-004" required><button class="btn secondary" type="submit">Buscar</button></form></div><p class="scanner-status" id="scanner-status" role="status"></p><div class="scanner-shell" id="scanner-shell" hidden><video id="qr-video" playsinline muted></video><canvas id="qr-canvas" hidden></canvas><div class="scan-guide" aria-hidden="true"></div><button class="btn secondary scanner-stop" id="stop-scanner" type="button">Cerrar</button></div></section><section class="panel"><p class="kicker" style="color:var(--coffee)">Cómo funciona</p><h2>Confirmar el consumo</h2><p>Después de leer el QR verifica el nombre del cliente, ingresa la clave del personal y pulsa <strong>Añadir sello</strong>. Wallet recibirá el cambio automáticamente.</p><p class="fine">Sólo se aceptan códigos que pertenezcan a clientes activos de esta cafetería.</p></section></div><section class="filter-panel panel"><p class="kicker" style="color:var(--coffee)">Búsqueda general</p><div class="filter-grid"><div class="field"><label for="admin-search">Cliente</label><input id="admin-search" type="search" placeholder="Nombre, KC, correo o teléfono"></div><div class="field"><label for="activity-action-filter">Movimiento</label><select id="activity-action-filter"><option value="">Todos</option><option value="stamp">Compra</option><option value="redeem">Canje</option><option value="birthday_reward">Regalo de cumpleaños</option></select></div><div class="field"><label for="activity-from">Desde</label><input id="activity-from" type="date"></div><div class="field"><label for="activity-to">Hasta</label><input id="activity-to" type="date"></div><button class="btn secondary" id="clear-filters" type="button">Limpiar</button></div><p class="filter-result" id="filter-result" role="status"></p></section><div class="table-wrap"><table><thead><tr><th>Cliente</th><th>Contacto</th><th>Avance</th><th>Premios</th><th>Acción manual</th></tr></thead><tbody id="rows"></tbody></table></div><section class="history-section"><div class="history-head"><div><p class="kicker" style="color:var(--coffee)">Auditoría</p><h2>Historial de movimientos</h2></div><p>Los registros anteriores a esta función conservan su fecha, pero no permiten reconstruir un balance confiable.</p></div><div class="table-wrap"><table><thead><tr><th>Fecha</th><th>Cliente</th><th>Movimiento</th><th>Balance anterior</th><th>Nuevo balance</th></tr></thead><tbody id="activity-rows"></tbody></table></div></section></section></main><script src="{_safe(base)}/assets/jsQR.js"></script>'''
    body = body.replace("ingresa la clave del personal y ", "")
    script = r'''<script nonce="__NONCE__">
const base=__BASE__;
let key='',customers=[],activities=[],stream=null,scanFrame=0;
const element=id=>document.getElementById(id);
function setScannerStatus(message,isError=false){const node=element('scanner-status');node.textContent=message;node.classList.toggle('error-text',isError)}
function rememberKey(){}
function openCustomer(customer){rememberKey();stopScanner();window.location.assign(customer.staff_scan_url)}
 function customerForCode(value){
  const text=String(value||'').trim();
  const staff=customers.find(customer=>{if(!customer.staff_scan_url)return false;try{const expected=new URL(customer.staff_scan_url,window.location.origin),candidate=new URL(text,window.location.origin);return expected.origin===candidate.origin&&expected.pathname===candidate.pathname}catch(error){return false}});
  if(staff)return staff;
  const numberMatch=text.toUpperCase().match(/^(?:(?:KC|BC)-?)?(\d+)$/);
  if(numberMatch)return customers.find(customer=>String(Number(customer.customer_number))===String(Number(numberMatch[1])));
  try{const qr=new URL(text,window.location.origin),configured=new URL(base,window.location.origin);if(qr.origin!==window.location.origin)return undefined;const prefix=configured.pathname.replace(/\/$/,'');const match=qr.pathname.match(new RegExp('^'+(prefix?prefix.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'):'')+'\/scan\/([^/]+)\/([^/]+)\/?$'));if(!match)return undefined;const number=decodeURIComponent(match[1]);return customers.find(customer=>String(Number(customer.customer_number))===String(Number(number)))}catch(error){return undefined}
 }
async function load(){
  const response=await fetch(base+'/api/customers',{credentials:'same-origin',cache:'no-store'});
  const data=await response.json();
  if(!response.ok)throw new Error(data.detail||'No se pudo acceder');
  customers=data.customers;activities=data.activity||[];rememberKey();
  for(const id of ['total','active','stamps','rewards'])element(id).textContent=data.summary[id];
  renderFiltered();element('access').hidden=true;element('dashboard').hidden=false;
}
const actionNames={stamp:'Compra con sello',visit:'Visita sin sello',purchase_correction:'Corrección de ticket',redeem:'Canje',birthday_reward:'Regalo de cumpleaños'};
const balance=activity=>activity.previous_stamps===null?null:{before:`${activity.previous_stamps} sellos · ${activity.previous_rewards} premios`,after:`${activity.new_stamps} sellos · ${activity.new_rewards} premios`};
function normalized(value){return String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase()}
function customerMatches(customer,query){return !query||normalized([customer.name,'KC-'+customer.customer_number,customer.email,customer.phone].join(' ')).includes(query)}
function cafeDay(value){
  const parsed=new Date(value);if(Number.isNaN(parsed.getTime()))return String(value).slice(0,10);
  const parts=new Intl.DateTimeFormat('en-US',{timeZone:'America/Mexico_City',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(parsed),values={};
  for(const part of parts)values[part.type]=part.value;return `${values.year}-${values.month}-${values.day}`
}
function emptyRow(target,colSpan,message){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=colSpan;cell.textContent=message;row.append(cell);target.append(row)}
function renderCustomers(filteredCustomers){
  const rows=element('rows');rows.replaceChildren();
  for(const customer of filteredCustomers){
    const row=document.createElement('tr');
    for(const value of [customer.name+(customer.demo?' · DEMO':'')+'\nKC-'+customer.customer_number,customer.phone+'\n'+customer.email,customer.stamps+' / 10',customer.rewards_available]){
      const cell=document.createElement('td');cell.textContent=value;row.append(cell)
    }
    const action=document.createElement('td'),link=document.createElement('a');
    link.href=customer.staff_scan_url;link.textContent='Abrir terminal';link.addEventListener('click',event=>{event.preventDefault();openCustomer(customer)});action.append(link);row.append(action);rows.append(row)
  }
  if(!rows.children.length)emptyRow(rows,5,'No hay clientes que coincidan con la búsqueda.')
}
function renderActivity(filteredActivity){
  const activityRows=element('activity-rows');activityRows.replaceChildren();
  const customerNames=new Map(customers.map(customer=>[customer.customer_number,customer.name]));
  for(const activity of filteredActivity){
    const row=document.createElement('tr'),values=[];
    const parsedDate=new Date(activity.created_at);
    values.push(Number.isNaN(parsedDate.getTime())?activity.created_at:new Intl.DateTimeFormat('es-MX',{dateStyle:'medium',timeStyle:'short'}).format(parsedDate));
    values.push((customerNames.get(activity.customer_number)||'Cliente')+'\nKC-'+activity.customer_number);
    values.push(actionNames[activity.action]||activity.action);
    const movementBalance=balance(activity);
    values.push(movementBalance?movementBalance.before:'No disponible');
    values.push(movementBalance?movementBalance.after:'No disponible');
    for(const [index,value] of values.entries()){
      const cell=document.createElement('td');cell.textContent=value;
      if(index===2)cell.className='movement-cell';
      if(!movementBalance&&index>=3)cell.className='legacy-balance';
      row.append(cell)
    }
    activityRows.append(row)
  }
  if(!activityRows.children.length)emptyRow(activityRows,5,'No hay movimientos que coincidan con los filtros.')
}
function renderFiltered(){
  const query=normalized(element('admin-search').value),action=element('activity-action-filter').value,from=element('activity-from').value,to=element('activity-to').value;
  const filteredCustomers=customers.filter(customer=>customerMatches(customer,query));
  const byNumber=new Map(customers.map(customer=>[customer.customer_number,customer]));
  const filteredActivity=activities.filter(activity=>{
    const customer=byNumber.get(activity.customer_number)||{name:'',customer_number:activity.customer_number,email:'',phone:''},day=cafeDay(activity.created_at);
    return customerMatches(customer,query)&&(!action||activity.action===action)&&(!from||day>=from)&&(!to||day<=to)
  });
  renderCustomers(filteredCustomers);renderActivity(filteredActivity);
  element('filter-result').textContent=`${filteredCustomers.length} cliente(s) · ${filteredActivity.length} movimiento(s)`
}
function stopScanner(){
  if(scanFrame)cancelAnimationFrame(scanFrame);scanFrame=0;
  if(stream)for(const track of stream.getTracks())track.stop();stream=null;
  element('qr-video').srcObject=null;element('scanner-shell').hidden=true
}
function scanVideo(){
  const video=element('qr-video'),canvas=element('qr-canvas');
  if(video.readyState>=2&&video.videoWidth){
    const scale=Math.min(1,900/video.videoWidth),width=Math.round(video.videoWidth*scale),height=Math.round(video.videoHeight*scale);
    canvas.width=width;canvas.height=height;
    const context=canvas.getContext('2d',{willReadFrequently:true});context.drawImage(video,0,0,width,height);
    const image=context.getImageData(0,0,width,height),result=jsQR(image.data,width,height,{inversionAttempts:'attemptBoth'});
    if(result){
      const customer=customerForCode(result.data);
      if(customer){setScannerStatus('Tarjeta encontrada. Abriendo terminal…');openCustomer(customer);return}
      setScannerStatus('Este QR no pertenece a un cliente activo de Kafenika.',true)
    }
  }
  scanFrame=requestAnimationFrame(scanVideo)
}
async function startScanner(){
  stopScanner();setScannerStatus('Solicitando acceso a la cámara…');
  if(typeof jsQR!=='function'){setScannerStatus('No se pudo cargar el lector QR. Usa la búsqueda manual.',true);return}
  if(!navigator.mediaDevices?.getUserMedia){setScannerStatus('Este navegador no permite usar la cámara. Usa la búsqueda manual.',true);return}
  try{
    stream=await navigator.mediaDevices.getUserMedia({audio:false,video:{facingMode:{ideal:'environment'},width:{ideal:1280},height:{ideal:720}}});
    const video=element('qr-video');video.srcObject=stream;await video.play();element('scanner-shell').hidden=false;
    setScannerStatus('Coloca el QR dentro del recuadro.');scanVideo()
  }catch(error){stopScanner();setScannerStatus('No fue posible abrir la cámara. Revisa el permiso del navegador o usa el número de cliente.',true)}
}
element('access-form').addEventListener('submit',async event=>{event.preventDefault();const error=element('error');error.hidden=true;try{const login=await fetch(base+'/api/staff/login',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({staff_key:element('key').value.trim()})});if(!login.ok)throw new Error('La clave del personal no es válida.');element('key').value='';await load();window.refreshStaffSession?.()}catch(reason){error.textContent=reason.message;error.hidden=false}});
element('lookup-form').addEventListener('submit',event=>{event.preventDefault();const customer=customerForCode(element('customer-id').value);if(customer)openCustomer(customer);else setScannerStatus('No encontramos ese número de cliente activo.',true)});
element('admin-search').addEventListener('input',renderFiltered);
for(const id of ['activity-action-filter','activity-from','activity-to'])element(id).addEventListener('change',renderFiltered);
element('clear-filters').addEventListener('click',()=>{for(const id of ['admin-search','activity-action-filter','activity-from','activity-to'])element(id).value='';renderFiltered()});
element('start-scanner').addEventListener('click',startScanner);
element('stop-scanner').addEventListener('click',stopScanner);
window.addEventListener('pagehide',stopScanner);
</script>'''.replace("__NONCE__", _nonce()).replace("__BASE__", json.dumps(base))
    body += script
    return _shell(f"Cafetería · {cafe_name}", cafe_name, base_url, body)


def promotions_page(cafe_name: str, base_url: str) -> str:
    base = base_url.rstrip("/")
    body = f'''<main class="section"><div class="section-head"><div><p class="kicker" style="color:var(--coffee)">Campañas Wallet</p><h1>Promociones personalizadas</h1></div><p>Segmenta clientes, revisa quién recibirá el mensaje y envíalo ahora o en una fecha específica.</p></div>
    <section id="promo-access" class="access panel"><h2>Acceso exclusivo del personal</h2><p>Usa la misma clave del panel de clientes.</p><form id="promo-access-form"><input class="key-input" id="promo-key" type="password" required autocomplete="current-password" placeholder="Clave del personal"><button class="btn">Entrar</button><div id="promo-error" class="error" hidden></div></form></section>
    <section id="promo-dashboard" hidden><nav class="admin-subnav"><a class="btn secondary" href="{_safe(base)}/clientes">← Clientes</a></nav>
    <section class="panel"><form id="campaign-form" class="promo-form"><div><p class="kicker" style="color:var(--coffee)">1 · Mensaje</p><h2>Nueva promoción</h2></div><div class="promo-fields">
    <div class="field"><label for="promo-title">Título</label><input id="promo-title" maxlength="60" required placeholder="Tarde de matcha"></div>
    <div class="field"><label for="promo-discount">Beneficio</label><input id="promo-discount" maxlength="40" required placeholder="20% de descuento"></div>
    <div class="field wide"><label for="promo-body">Mensaje</label><textarea id="promo-body" maxlength="240" required placeholder="Hola {{nombre}}, disfruta {{descuento}} en tu bebida favorita."></textarea><p class="fine">Puedes usar <strong>{{nombre}}</strong> y <strong>{{descuento}}</strong>.</p></div>
    <div class="field"><label for="promo-send-at">Enviar el</label><input id="promo-send-at" type="datetime-local" required></div><div class="field"><label for="promo-end-at">Válida hasta</label><input id="promo-end-at" type="datetime-local" required></div></div>
    <div><p class="kicker" style="color:var(--coffee)">2 · Audiencia</p><h2>Filtros acumulativos</h2></div><div class="promo-fields">
    <div class="field"><label for="min-stamps">Mínimo de sellos actuales</label><input id="min-stamps" type="number" min="0" max="10" value="0"></div>
    <div class="field"><label for="min-visits">Mínimo de compras históricas</label><input id="min-visits" type="number" min="0" value="0"></div>
    <div class="field"><label for="min-recent">Mínimo de compras recientes</label><input id="min-recent" type="number" min="0" value="0"></div>
    <div class="field"><label for="recent-days">Durante los últimos días</label><input id="recent-days" type="number" min="1" max="365" value="30"></div>
    <div class="field"><label for="inactive-days">Sin comprar desde hace</label><input id="inactive-days" type="number" min="1" max="730" placeholder="Opcional, en días"></div>
    <div class="field"><label for="favorite-drink-filter">Bebida favorita</label><select id="favorite-drink-filter"><option value="">Todas</option><option>Flat white</option><option>Latte</option><option>Americano</option><option>Cold brew</option><option>Matcha</option></select></div></div>
    <div class="promo-note"><strong>Cómo llega:</strong> Google Wallet muestra una notificación personalizada y conserva el mensaje durante la vigencia. Apple Wallet actualiza la promoción dentro de la tarjeta; Apple no permite usar las alertas de cambio para publicidad.</div>
    <div class="promo-actions"><button class="btn secondary" id="preview-promotion" type="button">Ver destinatarios</button><button class="btn" id="send-promotion" type="button">Enviar ahora</button><button class="btn gold" type="submit">Programar envío</button></div><div id="campaign-error" class="error" hidden></div><div id="campaign-success" class="success-banner" hidden></div></form></section>
    <section class="history-section"><div class="history-head"><div><p class="kicker" style="color:var(--coffee)">Vista previa</p><h2 id="audience-title">Destinatarios</h2></div><p class="audience-count" id="audience-count">Sin calcular</p></div><div class="table-wrap"><table><thead><tr><th>Cliente</th><th>Sellos</th><th>Compras históricas</th><th>Compras recientes</th><th>Última compra</th></tr></thead><tbody id="audience-rows"><tr><td colspan="5">Configura los filtros y pulsa “Ver destinatarios”.</td></tr></tbody></table></div></section>
    <section class="history-section"><div class="history-head"><div><p class="kicker" style="color:var(--coffee)">Auditoría</p><h2>Historial de promociones</h2></div><p>Los conteos de Apple son dispositivos actualizados; los de Google son pases encontrados.</p></div><div class="table-wrap"><table><thead><tr><th>Promoción</th><th>Programación · CDMX</th><th>Estado</th><th>Audiencia</th><th>Entrega Wallet</th><th>Acción</th></tr></thead><tbody id="campaign-rows"></tbody></table></div></section></section></main>'''
    script = r'''<script nonce="__NONCE__">
const promoBase=__BASE__;let promoKey='',promoCsrf='',editingCampaignId='';const el=id=>document.getElementById(id);
 function rememberPromoKey(){}
function headers(){return {'Content-Type':'application/json','X-CSRF-Token':promoCsrf}}
function cdmxDateToUtc(value){const match=String(value||'').match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/);if(!match)return new Date(NaN);const [,year,month,day,hour,minute]=match;return new Date(Date.UTC(Number(year),Number(month)-1,Number(day),Number(hour)+6,Number(minute)))}
function localInput(date){const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/Mexico_City',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(new Date(date)),values={};for(const part of parts)values[part.type]=part.value;return `${values.year}-${values.month}-${values.day}T${values.hour}:${values.minute}`}
function filters(){return {min_stamps:Number(el('min-stamps').value||0),min_lifetime_visits:Number(el('min-visits').value||0),min_recent_purchases:Number(el('min-recent').value||0),recent_days:Number(el('recent-days').value||30),inactive_days:el('inactive-days').value?Number(el('inactive-days').value):null,favorite_drink:el('favorite-drink-filter').value}}
function formatDate(value){if(!value)return '—';const parsed=new Date(value);return Number.isNaN(parsed.getTime())?value:new Intl.DateTimeFormat('es-MX',{timeZone:'America/Mexico_City',dateStyle:'medium',timeStyle:'short'}).format(parsed)+' CDMX'}
async function api(path,options={}){const response=await fetch(promoBase+path,{cache:'no-store',...options,headers:{...headers(),...(options.headers||{})}}),data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudo completar la operación');return data}
function renderCampaigns(campaigns){const rows=el('campaign-rows');rows.replaceChildren();for(const campaign of campaigns){const row=document.createElement('tr');const values=[campaign.title+'\n'+campaign.discount,formatDate(campaign.scheduled_for)+'\nHasta '+formatDate(campaign.ends_at),campaign.status,campaign.audience_count,`Google: ${campaign.google_count}\nApple: ${campaign.apple_device_count}\nFallidos: ${campaign.failed_count}`];for(const [index,value] of values.entries()){const cell=document.createElement('td');if(index===2){const badge=document.createElement('span');badge.className='status-pill '+value;badge.textContent={scheduled:'Programada',processing:'Enviando',sent:'Enviada',partial:'Parcial',expired:'Finalizada'}[value]||value;cell.append(badge)}else cell.textContent=value;row.append(cell)}const action=document.createElement('td');if(campaign.status==='scheduled'){const button=document.createElement('button');button.className='btn secondary';button.type='button';button.textContent='Editar';button.onclick=()=>editCampaign(campaign);action.append(button)}else action.textContent='—';row.append(action);rows.append(row)}if(!rows.children.length){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=6;cell.textContent='Aún no hay promociones.';row.append(cell);rows.append(row)}}
async function loadPromotions(){const session=await fetch(`${promoBase}/api/staff/session`,{credentials:'same-origin'}),sessionData=await session.json();if(!sessionData.authenticated)return;promoCsrf=sessionData.csrf_token||'';const data=await api('/api/promotions');rememberPromoKey();renderCampaigns(data.campaigns);el('promo-access').hidden=true;el('promo-dashboard').hidden=false}
async function preview(){const data=await api('/api/promotions/preview',{method:'POST',body:JSON.stringify({filters:filters()})}),rows=el('audience-rows');rows.replaceChildren();el('audience-count').textContent=`${data.count} cliente${data.count===1?'':'s'}`;for(const customer of data.recipients){const row=document.createElement('tr');for(const value of [customer.name+(customer.demo?' · DEMO':'')+'\nKC-'+customer.customer_number,customer.stamps,customer.lifetime_stamps,customer.recent_purchases,formatDate(customer.last_purchase)]){const cell=document.createElement('td');cell.textContent=value;row.append(cell)}rows.append(row)}if(!rows.children.length){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=5;cell.textContent='Ningún cliente cumple todos los filtros.';row.append(cell);rows.append(row)}return data}
function campaignPayload(sendNow){const start=sendNow?new Date():cdmxDateToUtc(el('promo-send-at').value),end=cdmxDateToUtc(el('promo-end-at').value);if(Number.isNaN(start.getTime())||Number.isNaN(end.getTime()))throw new Error('Selecciona fechas válidas para CDMX.');return {title:el('promo-title').value,discount:el('promo-discount').value,body:el('promo-body').value,scheduled_for:start.toISOString(),ends_at:end.toISOString(),filters:filters()}}
function editCampaign(campaign){if(campaign.status!=='scheduled')return;editingCampaignId=campaign.id;el('promo-title').value=campaign.title||'';el('promo-discount').value=campaign.discount||'';el('promo-body').value=campaign.body||'';el('promo-send-at').value=localInput(campaign.scheduled_for);el('promo-end-at').value=localInput(campaign.ends_at);const f=campaign.filters||{};for(const [id,key,defaultValue] of [['min-stamps','min_stamps',0],['min-visits','min_lifetime_visits',0],['min-recent','min_recent_purchases',0],['recent-days','recent_days',30],['inactive-days','inactive_days',''],['favorite-drink-filter','favorite_drink','']])el(id).value=f[key]??defaultValue;el('send-promotion').disabled=true;el('campaign-form').scrollIntoView({behavior:'smooth',block:'start'});el('campaign-form').querySelector('button[type="submit"]').textContent='Guardar cambios'}
async function submitCampaign(sendNow){const error=el('campaign-error'),success=el('campaign-success');error.hidden=true;success.hidden=true;try{const audience=await preview();if(!audience.count)throw new Error('No hay destinatarios con estos filtros.');const verb=editingCampaignId?'actualizar':(sendNow?'enviar ahora':'programar');if(!window.confirm(`Vas a ${verb} esta promoción para ${audience.count} cliente(s). ¿Continuar?`))return;const path=editingCampaignId?`/api/promotions/${encodeURIComponent(editingCampaignId)}`:'/api/promotions';const data=await api(path,{method:editingCampaignId?'PATCH':'POST',body:JSON.stringify(campaignPayload(sendNow&&!editingCampaignId))});editingCampaignId='';el('send-promotion').disabled=false;el('campaign-form').querySelector('button[type="submit"]').textContent='Programar promoción';success.textContent=sendNow?'La promoción quedó en la cola de envío.':(verb==='actualizar'?'La promoción fue actualizada.':'La promoción quedó programada.');success.hidden=false;await loadPromotions()}catch(reason){error.textContent=reason.message;error.hidden=false}}
el('promo-access-form').addEventListener('submit',async event=>{event.preventDefault();const error=el('promo-error');error.hidden=true;try{const login=await fetch(promoBase+'/api/staff/login',{method:'POST',headers:{'Content-Type':'application/json'},credentials:'same-origin',body:JSON.stringify({staff_key:el('promo-key').value.trim()})});if(!login.ok)throw new Error('La clave del personal no es válida.');el('promo-key').value='';await loadPromotions();window.refreshStaffSession?.()}catch(reason){error.textContent=reason.message;error.hidden=false}});
el('preview-promotion').addEventListener('click',()=>preview().catch(reason=>{el('campaign-error').textContent=reason.message;el('campaign-error').hidden=false}));
el('send-promotion').addEventListener('click',()=>submitCampaign(true));el('campaign-form').addEventListener('submit',event=>{event.preventDefault();submitCampaign(false)});
const now=new Date(),later=new Date(now.getTime()+7*86400000);el('promo-send-at').value=localInput(new Date(now.getTime()+3600000));el('promo-end-at').value=localInput(later);loadPromotions().catch(reason=>{el('promo-error').textContent=reason.message;el('promo-error').hidden=false});
</script>'''.replace('__NONCE__', _nonce()).replace('__BASE__', json.dumps(base))
    return _shell(f"Promociones · {cafe_name}", cafe_name, base_url, body + script)


def login_page(next_path: str = "/clientes", base_url: str = "", cafe_name: str = "Kafenika") -> str:
    """Small public shell used when a staff page has no session."""
    target = next_path if next_path.startswith("/") and not next_path.startswith("//") else "/clientes"
    base = base_url.rstrip("/")
    script = '''<script nonce="__NONCE__">
const form=document.getElementById('staff-login'),error=document.getElementById('staff-login-error');
form.addEventListener('submit',async event=>{event.preventDefault();error.hidden=true;try{const response=await fetch(__LOGIN__,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({staff_key:document.getElementById('staff-key').value})});const data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudo iniciar sesión');document.getElementById('staff-key').value='';window.location.assign(__TARGET__);}catch(reason){error.textContent=reason.message;error.hidden=false;}});
</script>'''.replace('__NONCE__', _nonce()).replace('__LOGIN__', _json(base+'/api/staff/login')).replace('__TARGET__', _json(target))
    body = f'''<main class="section"><section class="access panel"><p class="kicker" style="color:var(--coffee)">Acceso del equipo</p><h1>Bienvenido a { _safe(cafe_name) }</h1><p>Inicia sesión para consultar clientes, operaciones y métricas.</p><form id="staff-login"><label class="sr-only" for="staff-key">Clave del personal</label><input class="key-input" id="staff-key" type="password" autocomplete="current-password" required><button class="btn" type="submit">Entrar</button><div class="error" id="staff-login-error" hidden></div></form></section></main>'''
    return _shell(f"Acceso · {cafe_name}", cafe_name, base_url, body + script)


def dashboard_page(cafe_name: str, base_url: str) -> str:
    """Analytics dashboard; values are populated by the authenticated API."""
    base = base_url.rstrip("/")
    script = '''<script nonce="__NONCE__">
const dashboardBase=__BASE__,dashboardError=document.getElementById('dashboard-error');
async function loadDashboard(){{const response=await fetch(dashboardBase+'/api/analytics',{{credentials:'same-origin',cache:'no-store'}});if(response.status===401){{location.assign(dashboardBase+'/dashboard');return}}const data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudieron cargar las métricas');const c=data.customers||{{}},v=data.visits||{{}},r=data.rewards||{{}};for(const [id,value] of Object.entries({{total:c.total||0,active:c.active||0,blocked:c.blocked||0,'new-today':c.new_today||0,'new-7d':c.new_7_days||0,'new-30d':c.new_30_days||0,'visits-today':v.today||0,'visits-7d':v.last_7_days||0,'visits-30d':v.last_30_days||0,generated:r.generated||0,'stamp-generated':r.stamp_generated||0,'birthday-generated':r.birthday_generated||0,redeemed:r.redeemed||0,available:r.available||0,inactive:c.inactive||0,'never-purchased':c.never_purchased||0}}))document.getElementById(id).textContent=value;const favorites=document.getElementById('favorite-drinks');favorites.replaceChildren();const favoriteValues=Object.entries(data.favorite_drinks||{{}}),favoriteMax=Math.max(1,...favoriteValues.map(([,count])=>count)),favoriteTotal=favoriteValues.reduce((sum,[,count])=>sum+count,0);for(const [name,count] of favoriteValues){{const row=document.createElement('tr');const a=document.createElement('td');a.textContent=name;const b=document.createElement('td');b.textContent=`${count} (${favoriteTotal?Math.round(count/favoriteTotal*100):0}% de clientes con bebida favorita)`;const bar=document.createElement('div');bar.className='metric-bar';bar.style.width=(count/favoriteMax*100)+'%';b.append(bar);row.append(a,b);favorites.append(row)}}const campaigns=document.getElementById('campaign-rows');campaigns.replaceChildren();const campaignValues=(data.campaigns||[]).slice().sort((a,b)=>(b.delivery_rate||0)-(a.delivery_rate||0));let labeled=false;for(const campaign of campaignValues){{const row=document.createElement('tr');const label=!labeled&&campaign.audience>0?'Mayor tasa de entrega · ':'';if(label)labeled=true;for(const value of [label+campaign.title,campaign.status,campaign.audience,campaign.delivered,`${Math.round((campaign.delivery_rate||0)*100)}%`]){{const cell=document.createElement('td');cell.textContent=value;row.append(cell)}}campaigns.append(row)}}}}
loadDashboard().catch(reason=>{dashboardError.textContent=reason.message;dashboardError.hidden=false});
</script>'''.replace('__NONCE__', _nonce()).replace('__BASE__', _json(base)).replace('{{', '{').replace('}}', '}')
    cards = ''.join(f'<div class="summary-card"><strong id="{identifier}">0</strong><span>{label}</span></div>' for identifier,label in (
        ('total','Clientes'),('active','Activos'),('blocked','Bloqueados'),('new-today','Nuevos hoy'),('new-7d','Nuevos · 7 días'),('new-30d','Nuevos · 30 días'),('visits-today','Visitas hoy'),('visits-7d','Visitas · 7 días'),('visits-30d','Visitas · 30 días'),('generated','Premios generados'),('stamp-generated','Premios por sellos'),('birthday-generated','Premios de cumpleaños'),('redeemed','Premios canjeados'),('available','Premios disponibles'),('inactive','Inactivos'),('never-purchased','Nunca compraron'),))
    body = f'''<main class="section"><div class="section-head"><div><p class="kicker" style="color:var(--coffee)">Centro de inteligencia</p><h1>Dashboard analítico</h1></div><p>Clientes, visitas y recompensas calculados con la zona horaria del negocio.</p></div><div class="summary-grid analytics-grid">{cards}</div><div class="panel"><h2>Bebidas favoritas</h2><p>Porcentaje sobre clientes con bebida favorita registrada.</p><div class="table-wrap"><table><thead><tr><th>Bebida</th><th>Clientes y porcentaje</th></tr></thead><tbody id="favorite-drinks"></tbody></table></div><h2>Campañas</h2><p>La tasa de entrega es entregados ÷ audiencia; describe envíos registrados y no implica causalidad, recepción ni apertura.</p><div class="table-wrap"><table><thead><tr><th>Campaña</th><th>Estado</th><th>Audiencia</th><th>Entregados</th><th>Tasa</th></tr></thead><tbody id="campaign-rows"></tbody></table></div><div id="dashboard-error" class="error" hidden></div></div></main>'''
    return _shell(f"Dashboard · {cafe_name}", cafe_name, base_url, body + script)


def operations_page(cafe_name: str, base_url: str) -> str:
    """Operations queue with authenticated, CSRF-protected manual retry."""
    base = base_url.rstrip("/")
    script = '''<script nonce="__NONCE__">
const operationsBase=__BASE__,operationsRows=document.getElementById('operation-rows'),operationsError=document.getElementById('operations-error');
async function loadOperations(){{const session=await fetch(operationsBase+'/api/staff/session',{{credentials:'same-origin'}});const sessionData=await session.json();window.csrfToken=sessionData.csrf_token||'';const response=await fetch(operationsBase+'/api/operations',{{credentials:'same-origin',cache:'no-store'}});if(response.status===401){{location.assign(operationsBase+'/operaciones');return}}const data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudieron cargar las operaciones');for(const [id,value] of Object.entries(data.summary||{{}})){{const node=document.getElementById('summary-'+id);if(node)node.textContent=value}}operationsRows.replaceChildren();for(const job of data.jobs||[]){{const row=document.createElement('tr');for(const value of [job.type||job.job_type||'—',job.resource_id||'—',job.status||'No verificado',job.attempts||0,job.created_at||'—',job.last_attempt_at||'—',job.next_retry_at||'—',job.error_code||'—']){{const cell=document.createElement('td');cell.textContent=value;row.append(cell)}}const cell=document.createElement('td'),button=document.createElement('button');button.className='btn secondary';button.textContent='Reintentar';button.dataset.jobId=job.id;button.onclick=()=>retryJob(job.id);cell.append(button);row.append(cell);operationsRows.append(row)}}}}
async function retryJob(id){{const button=document.querySelector(`[data-job-id="${id}"]`);if(button)button.disabled=true;try{{const response=await fetch(operationsBase+'/api/operations/jobs/'+encodeURIComponent(id)+'/retry',{{method:'POST',credentials:'same-origin',headers:{{'X-CSRF-Token':window.csrfToken||''}}}});if(!response.ok){{const data=await response.json();throw new Error(data.detail||'No se pudo solicitar el reintento')}}await loadOperations()}}catch(error){{operationsError.textContent=error.message;operationsError.hidden=false}}finally{{if(button)button.disabled=false}}}}
loadOperations().catch(reason=>{operationsError.textContent=reason.message;operationsError.hidden=false});
</script>'''.replace('__NONCE__', _nonce()).replace('__BASE__', _json(base)).replace('{{', '{').replace('}}', '}')
    body = '''<main class="section"><div class="section-head"><div><p class="kicker" style="color:var(--coffee)">Fiabilidad</p><h1>Centro de operaciones</h1></div><p>Seguimiento de trabajos Wallet y recuperaciones pendientes.</p></div><div class="summary-grid"><div class="summary-card"><strong id="summary-pending">0</strong><span>Pendientes</span></div><div class="summary-card"><strong id="summary-retryable">0</strong><span>Reintentables</span></div><div class="summary-card"><strong id="summary-processing">0</strong><span>Procesando</span></div><div class="summary-card"><strong id="summary-failed">0</strong><span>Fallidos</span></div></div><div class="panel"><div id="operations-error" class="error" hidden></div><div class="table-wrap"><table><thead><tr><th>Tipo</th><th>Recurso</th><th>Estado</th><th>Intentos</th><th>Creado</th><th>Último intento</th><th>Próximo intento</th><th>Error</th><th>Acción</th></tr></thead><tbody id="operation-rows"><tr><td colspan="9">Cargando operaciones…</td></tr></tbody></table></div></div></main>'''
    return _shell(f"Operaciones · {cafe_name}", cafe_name, base_url, body + script)
