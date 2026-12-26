const {chromium}=require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const path=require('node:path');
const fs=require('node:fs');
const assert=require('node:assert/strict');
(async()=>{
  const browser=await chromium.launch({headless:true});
  const origin='http://127.0.0.1:8100', evidence=path.join(__dirname,'../docs/screenshots');
  fs.mkdirSync(evidence,{recursive:true});
  const desktop=await browser.newPage({viewport:{width:1440,height:1000}});
  const mobile=await browser.newPage({viewport:{width:390,height:844},isMobile:true,deviceScaleFactor:1,hasTouch:true});
  const errors=[]; const checkPage=async(page,path,name)=>{
    const response=await page.goto(origin+path,{waitUntil:'networkidle'});assert.equal(response.status(),200);
    const dims=await page.evaluate(()=>({scroll:document.documentElement.scrollWidth,view:innerWidth}));assert(dims.scroll<=dims.view+2,`${name} overflow ${JSON.stringify(dims)}`);
    const badImages=await page.locator('img').evaluateAll(images=>images.filter(img=>!img.loading||img.loading!=='lazy').filter(img=>!img.complete||!img.naturalWidth).map(img=>img.src));assert.deepEqual(badImages,[]);
    await page.screenshot({path:`${evidence}/${name}.png`,fullPage:true});
  };
  for (const p of [desktop,mobile]){p.on('pageerror', e=>errors.push(e.message));p.on('response',r=>{if(r.url().startsWith(origin)&&r.status()>=400) errors.push(`${r.status()} ${new URL(r.url()).pathname}`)});}
  await checkPage(desktop,'/','registro-desktop');await checkPage(mobile,'/','registro-mobile');
  await checkPage(mobile,'/menu','menu-mobile');await checkPage(desktop,'/menu','menu-desktop');
  await mobile.goto(origin+'/',{waitUntil:'networkidle'});
  await mobile.locator('#name').fill('Cliente de prueba');await mobile.locator('#phone').fill('55 '+String(Date.now()).slice(-8));await mobile.locator('#email').fill('prueba@example.invalid');
  await mobile.locator('#birth_date').fill('1998-02-14');await mobile.locator('#favorite_drink').selectOption('Latte');await mobile.locator('input[name=consent]').check();await mobile.locator('input[name=promotions_consent]').check();
  await Promise.all([mobile.waitForURL('**/customer/**'),mobile.getByRole('button',{name:/Crear mi tarjeta/}).click()]);
  const privateUrl=new URL(mobile.url());const customerNumber=privateUrl.pathname.split('/')[2];assert(/^\d+$/.test(customerNumber));
  await mobile.locator('img.customer-qr').scrollIntoViewIfNeeded();assert(await mobile.locator('img.customer-qr').evaluate(img=>img.complete&&img.naturalWidth>0));
  await mobile.screenshot({path:`${evidence}/tarjeta-mobile.png`,fullPage:true});
  await desktop.goto(origin+'/clientes',{waitUntil:'networkidle'});await desktop.locator('#key').fill(process.env.CAFE_STAFF_API_KEY || 'solertiacafe');await desktop.locator('#access-form button').click();
  await desktop.locator('#dashboard').waitFor({state:'visible'});assert(await desktop.getByText('Cliente de prueba').count());await desktop.screenshot({path:`${evidence}/clientes-desktop.png`,fullPage:true});
  await desktop.locator('#customer-id').fill('KC-'+customerNumber);await desktop.locator('#lookup-form button').click();await desktop.waitForURL('**/staff/customers/**');
  for(let index=0;index<10;index++){
    await desktop.locator('#catalog-product').selectOption('latte-grande');
    await desktop.locator('#catalog-quantity').fill('2');
    await desktop.locator('#catalog-add').click();
    const result=desktop.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/purchases'));
    await desktop.locator('#save-purchase').click();
    const response=await result;assert.equal(response.status(),200);
    assert.equal((await response.json()).purchase.awarded_stamps,1);
    await desktop.locator('#purchase-history-rows tr').filter({hasText:'KC-T'}).nth(index).waitFor({state:'visible'});
    await desktop.locator('#save-purchase').waitFor({state:'visible'});
  }
  await mobile.reload({waitUntil:'networkidle'});assert((await mobile.locator('.reward-box strong').textContent()).trim()==='1');
  await desktop.locator('button').filter({hasText:'Canjear bebida gratis'}).click();await desktop.waitForLoadState('networkidle');
  await mobile.reload({waitUntil:'networkidle'});assert((await mobile.locator('.reward-box strong').textContent()).trim()==='0');
  await desktop.goto(origin+'/promociones',{waitUntil:'networkidle'});await desktop.locator('#promo-dashboard').waitFor({state:'visible'});await desktop.screenshot({path:`${evidence}/promociones-desktop.png`,fullPage:true});
  const campaignTitle='Promo de prueba '+customerNumber;await desktop.locator('#promo-title').fill(campaignTitle);await desktop.locator('#promo-discount').fill('Un beneficio de prueba');await desktop.locator('#promo-body').fill('Hola, mensaje de prueba local.');
  desktop.on('dialog',dialog=>dialog.accept());await desktop.locator('#campaign-form button[type=submit]').click();await desktop.getByText(campaignTitle,{exact:false}).last().waitFor({state:'visible'});
  await desktop.getByRole('row').filter({hasText:campaignTitle}).getByRole('button',{name:'Editar',exact:true}).click();await desktop.locator('#promo-title').fill(campaignTitle+' editada');await desktop.locator('#campaign-form button[type=submit]').click();await desktop.getByText(campaignTitle+' editada',{exact:false}).last().waitFor({state:'visible'});
  await desktop.goto(origin+'/dashboard',{waitUntil:'networkidle'});await desktop.screenshot({path:`${evidence}/metricas-desktop.png`,fullPage:true});
  await desktop.goto(origin+'/operaciones',{waitUntil:'networkidle'});await desktop.screenshot({path:`${evidence}/operaciones-desktop.png`,fullPage:true});
  await mobile.goto(origin+'/clientes',{waitUntil:'networkidle'});await mobile.locator('#key').fill(process.env.CAFE_STAFF_API_KEY || 'solertiacafe');await mobile.locator('#access-form button').click();await mobile.locator('#dashboard').waitFor({state:'visible'});
  await checkPage(mobile,'/clientes','clientes-mobile');
  await checkPage(mobile,'/promociones','promociones-mobile');
  await checkPage(mobile,'/privacidad','privacidad-mobile');
  assert.deepEqual(errors,[]);await browser.close();console.log('Browser E2E: registration, QR, staff login, KC lookup, 10 stamps, redemption, campaign creation/edit, responsive pages and no script/resource errors.');
})().catch(error=>{console.error(error.message);process.exit(1)});
