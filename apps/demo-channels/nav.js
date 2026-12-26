// The links at the top of every portal page.
(()=>{const pages={'portfolio.html':'Portfolio','quality.html':'Quality','switch.html':'Off switch','audit.html':'Audit','agent.html':'Agent versions','review.html':'Deposit reviews','index.html':'Merchant chat'};
  const nav=document.createElement('nav'),here=location.pathname.split('/').pop();nav.className='site';nav.setAttribute('aria-label','Portal');
  for(const[page,text]of Object.entries(pages)){const a=document.createElement('a');a.textContent=text;a.href=page;if(page===here)a.setAttribute('aria-current','page');nav.append(a)}
  document.querySelector('main').prepend(nav)})();
