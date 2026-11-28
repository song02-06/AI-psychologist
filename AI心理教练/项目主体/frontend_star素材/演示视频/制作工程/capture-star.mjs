import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
const {chromium}=createRequire(new URL('../../../项目代码/frontend/frontend_unseen/package.json',import.meta.url))('playwright');
const root=fileURLToPath(new URL('.',import.meta.url));
const browser=await chromium.launch({channel:'chrome',headless:true});
const viewport={width:1530,height:800};
const ctx=await browser.newContext({viewport});
await ctx.route('**/api/**',route=>route.abort());
const page=await ctx.newPage();
async function open(page,path){
  await page.goto('http://127.0.0.1:5298/'+path+'.html');
  await page.evaluate(()=>document.fonts.ready);
  await page.waitForTimeout(900);
  console.log(path,(await page.locator('body').innerText()).slice(0,350));
}
for(const [name,path] of Object.entries({home:'index',permission:'self-coaching',support:'coaches'})){
  await open(page,path);
  if(name==='permission'){
    const ack=page.getByRole('button',{name:'我已知晓，开始使用'});
    if(await ack.isVisible()) await ack.click();
  }
  await page.screenshot({path:root+'网页原图/'+name+'.png'});
}
const rec=await browser.newContext({viewport,recordVideo:{dir:root+'滚动录像',size:viewport}});
await rec.route('**/api/**',route=>route.abort());
const growth=await rec.newPage();
await open(growth,'my-growth');
await growth.screenshot({path:root+'网页原图/growth.png',fullPage:true});
await growth.waitForTimeout(2000);
await growth.evaluate(()=>new Promise(done=>{
 const start=performance.now(), max=document.documentElement.scrollHeight-innerHeight;
 function frame(now){const p=Math.min(1,(now-start)/9500);scrollTo(0,max*p*p*(3-2*p));if(p<1)requestAnimationFrame(frame);else done();}
 requestAnimationFrame(frame);
}));
await growth.waitForTimeout(2500);
const video=growth.video();await rec.close();
const path=await video.path();
const {rename,rm}=await import('node:fs/promises');
const output=root+'滚动录像/我的成长滚动.webm';
await rm(output,{force:true});await rename(path,output);
await browser.close();


