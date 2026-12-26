"""Staff ticket entry and consumption reporting."""
from __future__ import annotations

from datetime import date

from .purchases import catalog_items
from .templates import _json, _nonce, _safe, _shell
from .membership import REWARD_TARGET


def purchase_panel(minimum_cents: int, day: date) -> str:
    minimum = f"${minimum_cents / 100:,.2f} MXN"
    options = "".join(
        f'<option value="{_safe(item["id"])}">{_safe(item["name"])}'
        f'{(" · " + _safe(item["size"])) if item["size"] else ""} · ${item["unit_price_cents"] / 100:,.2f}</option>'
        for item in catalog_items()
    )
    return f"""<section class="panel purchase-entry">
      <div class="history-head"><div><p class="kicker">Terminal de barra</p><h2 id="purchase-title">Registrar consumo</h2></div>
        <span class="tag" id="folio-display">Folio automático</span></div>
      <div id="edit-banner" class="purchase-edit-banner" hidden><strong>Corrección de ticket</strong><span id="edit-banner-text"></span></div>
      <div class="purchase-line">
        <div class="field"><label for="catalog-product">Producto y tamaño</label><select id="catalog-product">{options}</select></div>
        <div class="field"><label for="catalog-quantity">Cantidad</label><input id="catalog-quantity" type="number" min="1" max="99" value="1" inputmode="numeric"></div>
        <button id="catalog-add" class="btn secondary" type="button">Agregar</button>
      </div>
      <div id="cart-lines" class="cart-lines"></div>
      <form id="purchase-form">
        <input id="purchase-event-id" type="hidden">
        <div class="purchase-meta">
          <div class="field"><label for="business-date">Fecha del consumo</label><input id="business-date" type="date" value="{day.isoformat()}" required></div>
          <div class="field"><label for="purchase-discount">Descuento (MXN)</label><input id="purchase-discount" type="number" min="0" step="0.01" value="0" inputmode="decimal"></div>
          <div class="field full"><label for="invoice-reference">Referencia de factura (opcional)</label><input id="invoice-reference" maxlength="120"></div>
          <div class="field full" id="edit-reason-field" hidden><label for="edit-reason">Motivo de la corrección</label><textarea id="edit-reason" maxlength="300" rows="2"></textarea></div>
        </div>
        <div class="purchase-total"><span>Subtotal</span><strong id="purchase-subtotal">$0.00</strong></div>
        <div class="purchase-total"><span>Total a registrar</span><strong id="purchase-total">$0.00</strong></div>
        <div class="stamp-rule" id="stamp-rule">Un sello por ticket de {minimum} o más.</div>
        <div class="purchase-actions"><button class="btn" id="save-purchase" type="submit">Guardar consumo</button>
          <button class="btn secondary" id="new-purchase" type="button">Nuevo ticket</button>
          <button class="btn secondary" id="void-purchase" type="button" hidden>Anular ticket</button></div>
      </form>
      <div id="purchase-error" class="purchase-error" role="status" aria-live="polite" hidden></div>
    </section>"""


def purchase_history_panel() -> str:
    return """<section class="panel purchase-history">
      <div class="history-head"><div><h2>Consumos del cliente</h2></div></div>
      <div class="summary-grid"><div class="summary-card"><strong id="customer-visits">0</strong><span>Tickets activos</span></div>
        <div class="summary-card"><strong id="customer-qualifying">0</strong><span>Tickets calificados</span></div>
        <div class="summary-card"><strong id="customer-spend">$0</strong><span>Consumos registrados</span></div></div>
      <div class="table-wrap"><table><thead><tr><th>Folio</th><th>Fecha</th><th>Productos</th><th>Total</th><th>Sello</th><th>Estado</th><th>Acciones</th></tr></thead>
      <tbody id="purchase-history-rows"></tbody></table></div>
    </section>"""


def purchase_script(base: str, number: str, token: str, minimum_cents: int, day: date) -> str:
    script = r'''<script nonce="__NONCE__">
(() => {
const base=__BASE__, number=__NUMBER__, token=__TOKEN__, minimumCents=__MINIMUM__, today=__TODAY__, catalog=__CATALOG__, target=__TARGET__;
const el=id=>document.getElementById(id);
const money=c=>new Intl.NumberFormat('es-MX',{style:'currency',currency:'MXN'}).format(Number(c||0)/100);
let csrf='',cart=[],editing=null,busy=false,requestedEdit=new URLSearchParams(location.search).get('purchase');
const findProduct=id=>editing?.items?.find(item=>item.product_id===id)||catalog.find(item=>item.id===id);
const lineTotal=line=>Number(findProduct(line.product_id)?.unit_price_cents||0)*line.quantity;
const subtotal=()=>cart.reduce((sum,line)=>sum+lineTotal(line),0);
const discount=()=>Math.max(0,Math.round(Number(el('purchase-discount').value||0)*100));
const total=()=>subtotal()-discount();
function status(message,error=false){
    const node=el('purchase-error');node.textContent=message;node.hidden=!message;
    node.className=(error?'error':'success-banner')+' purchase-error';
}
function renderCart(){
    const root=el('cart-lines');root.replaceChildren();
    cart.forEach((line,index)=>{
        const product=findProduct(line.product_id),row=document.createElement('div');row.className='cart-line';
        const label=document.createElement('span'),name=document.createElement('strong'),detail=document.createElement('small');
        name.textContent=product?.name||line.product_id;detail.textContent=[product?.size,money(product?.unit_price_cents)].filter(Boolean).join(' · ');
        label.append(name,detail);
        const qty=document.createElement('input');qty.className='cart-quantity';qty.type='number';qty.min=1;qty.max=99;qty.value=line.quantity;qty.setAttribute('aria-label','Cantidad de '+name.textContent);
        qty.addEventListener('change',()=>{line.quantity=Math.min(99,Math.max(1,Math.trunc(Number(qty.value)||1)));renderCart()});
        const amount=document.createElement('strong');amount.textContent=money(lineTotal(line));
        const remove=document.createElement('button');remove.type='button';remove.className='btn secondary';remove.textContent='Quitar';
        remove.addEventListener('click',()=>{cart.splice(index,1);renderCart()});
        row.append(label,qty,amount,remove);root.append(row);
    });
    if(!cart.length){const empty=document.createElement('p');empty.className='fine';empty.textContent='Agrega productos del menú.';root.append(empty)}
    el('purchase-subtotal').textContent=money(subtotal());el('purchase-total').textContent=money(total());
    const minimum=Number(editing?.minimum_cents||minimumCents),awarded=Number(editing?.awarded_stamps||0)>0,qualifies=total()>=minimum;
    const rule=el('stamp-rule');
    rule.textContent=total()<0?'El descuento supera el subtotal.':awarded?'Este ticket ya recibió su sello. La corrección conservará ese sello.':qualifies?'Este ticket califica para un sello.':'Importe mínimo '+money(minimum)+' para un sello. Se registrará una visita.';
    rule.className='stamp-rule'+(total()>=0&&(qualifies||awarded)?' qualifies':'');
    el('save-purchase').disabled=busy||!cart.length||total()<0;el('catalog-add').disabled=busy;el('new-purchase').disabled=busy;
}
function resetCart(){
    editing=null;cart=[];el('purchase-form').reset();el('business-date').value=today;el('business-date').disabled=false;
    el('purchase-event-id').value='';el('edit-reason').value='';el('edit-reason').required=false;el('edit-reason-field').hidden=true;
    el('edit-banner').hidden=true;el('void-purchase').hidden=true;el('folio-display').textContent='Folio automático';
    el('purchase-title').textContent='Registrar consumo';el('save-purchase').textContent='Guardar consumo';renderCart();
}
function editPurchase(purchase){
    if(busy)return;editing=purchase;cart=purchase.items.map(item=>({product_id:item.product_id,quantity:Number(item.quantity)}));
    el('business-date').value=purchase.business_date;el('business-date').disabled=true;el('invoice-reference').value=purchase.invoice_reference||'';
    el('purchase-discount').value=(Number(purchase.discount_cents||0)/100).toFixed(2);el('purchase-event-id').value='';
    el('edit-reason').value='';el('edit-reason').required=true;el('edit-reason-field').hidden=false;
    el('folio-display').textContent=purchase.ticket;el('purchase-title').textContent='Corregir ticket';
    el('edit-banner').hidden=false;el('edit-banner-text').textContent='Revisión '+purchase.revision+' · '+purchase.ticket+' · '+(purchase.awarded_stamps?'Sello otorgado y conservado.':'Sin sello previo.');
    el('void-purchase').hidden=purchase.status==='voided';el('save-purchase').textContent='Guardar corrección';renderCart();el('purchase-title').scrollIntoView({block:'center'});
}
async function api(path,method='GET',payload){
    const response=await fetch(base+path,{method,credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:payload===undefined?undefined:JSON.stringify(payload)});
    const data=await response.json();
    if(!response.ok){const error=new Error(typeof data.detail==='string'?data.detail:'No se pudo guardar el consumo. Revisa los datos.');error.status=response.status;throw error}
    return data;
}
const linesText=items=>(items||[]).map(i=>[i.name,i.size,'× '+i.quantity,'· '+money(i.unit_price_cents)].filter(Boolean).join(' ')).join('\n');
async function showHistory(purchase,row){
    try{
        if(row.nextElementSibling?.dataset.history===purchase.id){row.nextElementSibling.remove();return}
        const {history}=await api('/api/purchases/'+encodeURIComponent(purchase.id)+'/history');
        const detail=document.createElement('tr'),cell=document.createElement('td');detail.dataset.history=purchase.id;cell.colSpan=7;
        for(const revision of history){const block=document.createElement('div');block.className='purchase-detail';block.style.whiteSpace='pre-line';
            const before=revision.purchase_before,after=revision.purchase_after;
            block.textContent='Revisión '+after.revision+' · '+(revision.correction_reason||'Registro inicial')+' · '+new Date(revision.created_at).toLocaleString('es-MX')+'\n'+(before?'Antes: '+money(before.total_cents)+'\n'+linesText(before.items)+'\n':'')+'Después: '+money(after.total_cents)+'\n'+linesText(after.items);cell.append(block)}
        detail.append(cell);row.after(detail);
    }catch(error){status(error.message,true)}
}
async function loadPurchases(){
    const data=await api('/api/purchases?customer_number='+encodeURIComponent(number));
    const root=el('purchase-history-rows');root.replaceChildren();
    for(const purchase of data.purchases){
        const row=document.createElement('tr');
        for(const value of [purchase.ticket,purchase.business_date,linesText(purchase.items),money(purchase.total_cents),purchase.awarded_stamps?'Sí':'No',purchase.status==='voided'?'Anulado':purchase.revision>1?'Corregido':'Activo']){
            const cell=document.createElement('td');cell.textContent=value;row.append(cell);
        }
        const tools=document.createElement('td');
        const edit=document.createElement('button');edit.type='button';edit.className='btn secondary';edit.textContent='Editar';edit.addEventListener('click',()=>editPurchase(purchase));
        const history=document.createElement('button');history.type='button';history.className='btn secondary';history.textContent='Ajustes';history.addEventListener('click',()=>showHistory(purchase,row));
        tools.append(edit,document.createTextNode(' '),history);row.append(tools);root.append(row);
    }
    if(!root.children.length){const row=document.createElement('tr'),cell=document.createElement('td');cell.colSpan=7;cell.textContent='Aún no hay consumos registrados.';row.append(cell);root.append(row)}
    el('customer-visits').textContent=data.summary.visits;el('customer-qualifying').textContent=data.summary.qualifying;el('customer-spend').textContent=money(data.summary.total_spend_cents);
    if(requestedEdit){const selected=data.purchases.find(p=>p.id===requestedEdit);requestedEdit=null;if(selected)editPurchase(selected)}
}
function updateBalance(data){
    const displayed=data.stamps===0&&data.rewards_available>data.birthday_rewards_available?target:data.stamps;
    el('stamps-value').textContent=displayed+' de '+target+' sellos';
    el('customer-visit-label').textContent=data.visits_registered;
    el('purchase-rewards').textContent=data.rewards_available+' bebida(s) gratis disponible(s).';
    el('redeem-button').disabled=!data.rewards_available;
    [...el('purchase-stamps').children].forEach((stamp,index)=>{
        const earned=index<displayed,dog=index===target-1;
        stamp.classList.toggle('filled',earned);
        stamp.setAttribute('aria-label',(dog?'Recompensa':'Sello '+(index+1))+(earned?', completado':', pendiente'));
        stamp.querySelector('img').src=base+'/assets/kafenika/'+(dog?'dog':'mask')+'-'+(earned?'earned':'empty')+'.png';
    });
}
async function save(voided=false){
    if(busy)return;if(!cart.length&&!voided){status('Agrega un producto.',true);return}
    if(editing&&!el('edit-reason').value.trim()){status('Escribe el motivo del ajuste.',true);return}
    if(voided&&!confirm('¿Anular '+editing.ticket+'? El ajuste quedará en el historial y se conservará cualquier sello concedido.'))return;
    busy=true;renderCart();el('void-purchase').disabled=true;status('Guardando consumo…');
    const event=el('purchase-event-id');if(!event.value)event.value=crypto.randomUUID();
    const payload={event_id:event.value,business_date:el('business-date').value,items:cart.map(({product_id,quantity})=>({product_id,quantity})),discount_cents:discount(),invoice_reference:el('invoice-reference').value.trim()};
    if(editing){Object.assign(payload,{expected_revision:editing.revision,reason:el('edit-reason').value.trim(),voided})}
    try{
        const path=editing?'/api/purchases/'+encodeURIComponent(editing.id):'/api/scan/'+encodeURIComponent(number)+'/'+encodeURIComponent(token)+'/purchases';
        const data=await api(path,editing?'PATCH':'POST',payload);
        status(data.purchase.ticket+' · '+data.message);updateBalance(data.customer);resetCart();await loadPurchases();await loadCustomerDetails('',true);
        if(data.wallet_status!=='completed'&&data.wallet_status!=='not_required')status(data.purchase.ticket+' · '+data.message+' Wallet pendiente de sincronización.');
    }catch(error){status(error.message,true);if(error.status===409){requestedEdit=null;await loadPurchases().catch(()=>{});}}
    finally{busy=false;el('void-purchase').disabled=false;renderCart()}
}
el('catalog-add').addEventListener('click',()=>{
    const id=el('catalog-product').value,quantity=Math.trunc(Number(el('catalog-quantity').value));
    if(!id||quantity<1||quantity>99||!Number.isInteger(quantity)){status('Selecciona un producto y cantidad válidos.',true);return}
    const line=cart.find(item=>item.product_id===id);
    if(line){line.quantity=Math.min(99,line.quantity+quantity)}else cart.push({product_id:id,quantity});
    el('catalog-quantity').value=1;renderCart();
});
el('purchase-discount').addEventListener('input',renderCart);
el('purchase-form').addEventListener('submit',event=>{event.preventDefault();save()});
el('new-purchase').addEventListener('click',()=>{resetCart();status('')});
el('void-purchase').addEventListener('click',()=>save(true));
resetCart();
fetch(base+'/api/staff/session',{credentials:'same-origin',cache:'no-store'}).then(r=>r.json()).then(session=>{
    if(!session.authenticated)throw new Error('Inicia sesión como personal.');
    csrf=session.csrf_token;return loadPurchases();
}).catch(error=>status(error.message,true));
})();
</script>'''
    return (script.replace("__NONCE__", _nonce()).replace("__BASE__", _json(base))
            .replace("__NUMBER__", _json(number)).replace("__TOKEN__", _json(token))
            .replace("__MINIMUM__", str(minimum_cents)).replace("__TODAY__", _json(day.isoformat()))
            .replace("__CATALOG__", _json(catalog_items())).replace("__TARGET__", str(REWARD_TARGET)))


def purchases_page(cafe_name: str, base_url: str, minimum_cents: int = 15000) -> str:
    base = _safe(base_url.rstrip("/"))
    body = f'''<main class="section"><div class="section-head"><div><p class="kicker">Panel interno</p><h1>Consumos Kafenika</h1></div>
      <p><a class="btn secondary" href="{base}/clientes">Escanear cliente</a></p></div>
      <section class="summary-grid"><div class="summary-card"><strong id="all-spend">$0</strong><span>Ventas registradas</span></div>
      <div class="summary-card"><strong id="all-visits">0</strong><span>Tickets activos</span></div>
      <div class="summary-card"><strong id="all-qualifying">0</strong><span>Tickets calificados</span></div>
      <div class="summary-card"><strong id="all-average">$0</strong><span>Ticket promedio</span></div></section>
      <section class="panel filter-panel"><div class="filter-grid">
        <div class="field"><label for="purchase-search">Cliente o folio</label><input id="purchase-search" type="search" placeholder="KC-001 o KC-T000001"></div>
        <div class="field"><label for="purchase-from">Desde</label><input id="purchase-from" type="date"></div>
        <div class="field"><label for="purchase-to">Hasta</label><input id="purchase-to" type="date"></div>
        <button class="btn secondary" id="purchase-clear" type="button">Limpiar</button></div></section>
      <div id="global-purchase-error" class="error" role="alert" hidden></div>
      <section class="panel purchase-history"><h2>Tickets registrados</h2><div class="table-wrap"><table>
      <thead><tr><th>Folio</th><th>Cliente</th><th>Fecha</th><th>Productos</th><th>Total</th><th>Sello</th><th>Estado</th><th>Acciones</th></tr></thead>
      <tbody id="all-purchase-rows"></tbody></table></div></section>
      <section class="panel purchase-history"><h2>Productos vendidos</h2><p class="fine">Cantidades e importes brutos de los tickets activos del periodo.</p>
      <div class="table-wrap"><table><thead><tr><th>Producto</th><th>Tamaño</th><th>Cantidad</th><th>Importe bruto</th></tr></thead><tbody id="product-ranking"></tbody></table></div></section>
      </main>'''
    script = r'''<script nonce="__NONCE__">
(() => {
const base=__BASE__,el=id=>document.getElementById(id),money=c=>new Intl.NumberFormat('es-MX',{style:'currency',currency:'MXN'}).format(Number(c||0)/100);
let purchases=[];
function error(message){const node=el('global-purchase-error');node.textContent=message;node.hidden=!message}
function lines(items){return (items||[]).map(i=>[i.name,i.size,'× '+i.quantity,'· '+money(i.unit_price_cents)].filter(Boolean).join(' ')).join('\n')}
function rowFor(values){const row=document.createElement('tr');for(const value of values){const cell=document.createElement('td');cell.textContent=value;row.append(cell)}return row}
async function showHistory(purchase,row){
    try{
        if(row.nextElementSibling?.dataset.history===purchase.id){row.nextElementSibling.remove();return}
        const response=await fetch(base+'/api/purchases/'+encodeURIComponent(purchase.id)+'/history',{credentials:'same-origin',cache:'no-store'});
        const data=await response.json();if(!response.ok)throw new Error(data.detail||'No se pudo cargar el historial');
        const detail=document.createElement('tr'),cell=document.createElement('td');detail.dataset.history=purchase.id;cell.colSpan=8;
        for(const revision of data.history){const block=document.createElement('p');block.className='purchase-detail';block.style.whiteSpace='pre-line';
            const before=revision.purchase_before,after=revision.purchase_after;
            block.textContent='Revisión '+after.revision+' · '+(revision.correction_reason||'Registro inicial')+' · '+new Date(revision.created_at).toLocaleString('es-MX')+'\n'+(before?'Antes: '+money(before.total_cents)+'\n'+lines(before.items)+'\n':'')+'Después: '+money(after.total_cents)+'\n'+lines(after.items);cell.append(block)}
        detail.append(cell);row.after(detail);
    }catch(reason){error(reason.message)}
}
function render(){
    const search=el('purchase-search').value.trim().toLowerCase(),from=el('purchase-from').value,to=el('purchase-to').value;
    const filtered=purchases.filter(p=>(!search||p.ticket.toLowerCase().includes(search)||('kc-'+p.customer_number).toLowerCase().includes(search))&&(!from||p.business_date>=from)&&(!to||p.business_date<=to));
    const table=el('all-purchase-rows');table.replaceChildren();let spend=0,qualified=0,visits=0;const products=new Map();
    for(const p of filtered){
        if(p.status==='active'){
            visits++;spend+=Number(p.total_cents);qualified+=Number(Boolean(p.qualifies));
            for(const item of p.items){const entry=products.get(item.product_id)||{name:item.name,size:item.size,quantity:0,gross:0};
                entry.quantity+=Number(item.quantity);entry.gross+=Number(item.line_total_cents);products.set(item.product_id,entry)}
        }
        const row=rowFor([p.ticket,'KC-'+p.customer_number,p.business_date,lines(p.items),money(p.total_cents),p.awarded_stamps?'Sí':'No',p.status==='voided'?'Anulado':p.revision>1?'Corregido':'Activo']);
        const tools=document.createElement('td'),edit=document.createElement('a');edit.className='btn secondary';edit.textContent='Editar';edit.href=base+'/staff/customers/'+encodeURIComponent(p.customer_number)+'/scan?purchase='+encodeURIComponent(p.id);
        const history=document.createElement('button');history.type='button';history.className='btn secondary';history.textContent='Ajustes';history.addEventListener('click',()=>showHistory(p,row));
        tools.append(edit,document.createTextNode(' '),history);row.append(tools);table.append(row);
    }
    if(!table.children.length){const row=rowFor(['No hay tickets para estos filtros.']);row.firstChild.colSpan=8;table.append(row)}
    el('all-spend').textContent=money(spend);el('all-visits').textContent=visits;el('all-qualifying').textContent=qualified;el('all-average').textContent=money(visits?Math.round(spend/visits):0);
    const ranking=el('product-ranking');ranking.replaceChildren();
    for(const item of [...products.values()].sort((a,b)=>b.quantity-a.quantity||a.name.localeCompare(b.name)))ranking.append(rowFor([item.name,item.size||'Único',item.quantity,money(item.gross)]));
    if(!ranking.children.length){const row=rowFor(['Sin ventas registradas.']);row.firstChild.colSpan=4;ranking.append(row)}
}
el('purchase-search').addEventListener('input',render);
for(const id of ['purchase-from','purchase-to'])el(id).addEventListener('change',render);
el('purchase-clear').addEventListener('click',()=>{el('purchase-search').value='';el('purchase-from').value='';el('purchase-to').value='';render()});
fetch(base+'/api/purchases',{credentials:'same-origin',cache:'no-store'}).then(async response=>{if(!response.ok)throw new Error('Inicia sesión como personal.');return response.json()}).then(data=>{purchases=data.purchases;render()}).catch(reason=>error(reason.message));
})();
</script>'''.replace("__NONCE__", _nonce()).replace("__BASE__", _json(base_url.rstrip("/")))
    return _shell(f"Consumos · {cafe_name}", cafe_name, base_url, body + script)
