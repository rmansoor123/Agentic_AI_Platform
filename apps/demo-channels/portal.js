// Shared by the portal pages: sign-in, calls and small builders. Text is always set as text, never as HTML.
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=text;if(cls)e.className=cls;return e};
let token;
async function signIn(){const r=await fetch('/v1/dev/token',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({org_id:'org_demo',user_id:'usr_admin'})});
  if(!r.ok)throw new Error('Sign-in failed');token=(await r.json()).access_token}
async function api(path,body,again=true){
  if(!token)await signIn();
  const r=await fetch('/v1/portal/'+path,{method:body?'POST':'GET',headers:{'content-type':'application/json',authorization:'Bearer '+token},body:body&&JSON.stringify(body)});
  if(r.status===401&&again){token=null;return api(path,body,false)}
  if(!r.ok)throw new Error((await r.json()).detail||'Request failed');return r}
const load=async(path,body)=>(await api(path,body)).json();
function save(name,blob){const a=el('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}
const when=t=>t?new Date(t).toLocaleString():'';
function table(head,rows,numbers=[]){const w=el('div','','wide'),t=el('table'),h=el('tr'),n=i=>numbers.includes(i)?'n':'';w.tabIndex=0;w.setAttribute('role','region');w.setAttribute('aria-label',head.join(', '));
  head.forEach((x,i)=>{const c=el('th',x,n(i));c.scope='col';h.append(c)});t.append(h);
  for(const r of rows){const tr=el('tr');r.forEach((x,i)=>{const c=el('td','',n(i));c.append(x??'');tr.append(c)});t.append(tr)}w.append(t);return w}
