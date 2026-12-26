// Every page of the portal, by group. The home page shows all of them; the links at the top show the group of this page.
const groups={
 'Build':[['ideas.html','Ideas','Propose an agent, see its score and whether one like it exists'],['builder.html','Builder','Make an agent from a template, without code'],['playground.html','Playground','Try one version, or two side by side, on made-up systems'],['catalog.html','Catalog','Agents, tools, collections, prompts and templates']],
 'Release':[['approve.html','Agent approvals','New versions that wait for a security, privacy or risk reviewer'],['agent.html','Agent versions','Scorecards and what is in service']],
 'Run':[['portfolio.html','Portfolio','Cost, use and value of every agent'],['quality.html','Quality','Experiments, failures and lessons'],['audit.html','Audit','Every conversation with its evidence'],['switch.html','Off switch','Stop an agent, a tool or everything']],
 'Work with agents':[['index.html','Merchant chat','Support on a card reader or on the web'],['support.html','Support desk','Take over conversations an agent could not finish'],['review.html','Review queues','Deposit holds, underwriting and discounts'],['crm.html','Sales sidebar','Meeting briefs and email drafts'],['memory.html','My memories','What agents remember about you']]};
(()=>{const here=location.pathname.split('/').pop(),nav=document.createElement('nav'),mine=Object.values(groups).find(g=>g.some(p=>p[0]===here))||[];nav.className='site';nav.setAttribute('aria-label','Portal');
  for(const[page,text]of[['home.html','Home'],...mine]){const a=document.createElement('a');a.textContent=text;a.href=page;if(page===here)a.setAttribute('aria-current','page');nav.append(a)}
  document.querySelector('main').prepend(nav)})();
