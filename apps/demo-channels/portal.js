// Shared by the portal pages: sign-in, calls and small builders. Text is always set as text, never as HTML.
const $=id=>document.getElementById(id);
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined&&text!==null)e.textContent=text;if(cls)e.className=cls;return e};
// A page that is not for the administrator names its person: <body data-user="usr_sue">.
let token;// The administrator pages work for either organization; the choice is made on the packs page and lasts until the tab closes.
const org=()=>document.body.dataset.user?'org_demo':sessionStorage.getItem('org')||'org_demo';
const person=()=>({org_id:org(),user_id:document.body.dataset.user||'usr_admin',subtenant_id:document.body.dataset.subtenant});
async function signIn(){const r=await fetch('/v1/dev/token',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(person())});
  if(!r.ok)throw new Error('Sign-in failed');token=(await r.json()).access_token}
async function direct(method,path,body,again=true){
  if(!token)await signIn();
  const r=await fetch(path,{method,headers:{'content-type':'application/json',authorization:'Bearer '+token},body:body&&JSON.stringify(body)});
  if(r.status===401&&again){token=null;return direct(method,path,body,false)}
  if(!r.ok)throw new Error((await r.json().catch(()=>({}))).detail||'Request failed');return r}
const api=(path,body)=>direct(body?'POST':'GET','/v1/portal/'+path,body);
const load=async(path,body)=>(await api(path,body)).json();
function save(name,blob){const a=el('a');a.href=URL.createObjectURL(blob);a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)}
const when=t=>t?new Date(t).toLocaleString():'';
function table(head,rows,numbers=[]){const w=el('div','','wide'),t=el('table'),h=el('tr'),n=i=>numbers.includes(i)?'n':'';w.tabIndex=0;w.setAttribute('role','region');w.setAttribute('aria-label',head.join(', '));
  head.forEach((x,i)=>{const c=el('th',x,n(i));c.scope='col';h.append(c)});t.append(h);
  for(const r of rows){const tr=el('tr');r.forEach((x,i)=>{const c=el('td','',n(i));c.append(x??'');tr.append(c)});t.append(tr)}w.append(t);return w}
// Shows a job's progress and any error in one status line, and keeps its button from being pressed twice.
async function busy(button,line,text,job){if(button)button.disabled=true;line.className='soft';line.textContent=text;
  try{const done=await job();line.textContent=done||''}catch(e){line.className='bad';line.textContent=e.message}finally{if(button)button.disabled=false}}
const button=(text,cls,go)=>{const b=el('button',text,cls);b.type='button';b.onclick=()=>go(b);return b};
function choices(select,values,chosen){select.replaceChildren(...values.map(v=>{const[value,text]=Array.isArray(v)?v:[v,v],o=el('option',text);o.value=value;o.selected=value===chosen;return o}))}
function pairs(list){const d=el('dl','','facts');for(const[k,v]of list){if(v===undefined||v===null||v==='')continue;d.append(el('dt',k),el('dd',Array.isArray(v)?v.join(', ')||'none':String(v)))}return d}
// What an agent sends to a page, event by event.
async function follow(session,on,signal,last='0'){while(!signal?.aborted){try{const r=await direct('GET',`/v1/streams/${session}?after=${last}`),rd=r.body.pipeThrough(new TextDecoderStream()).getReader();let buf='';
  for(;;){const{value,done}=await rd.read();if(done||signal?.aborted)break;buf+=value;let i;while((i=buf.indexOf('\n\n'))>=0){const f={};buf.slice(0,i).split('\n').forEach(l=>{const k=l.indexOf(': ');if(k>0)f[l.slice(0,k)]=l.slice(k+2)});buf=buf.slice(i+2);if(f.event){last=f.id;on[f.event]?.(JSON.parse(f.data))}}}}
  catch{await new Promise(r=>setTimeout(r,1500))}}}
