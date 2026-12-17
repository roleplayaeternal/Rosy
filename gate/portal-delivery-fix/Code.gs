const RULES_ = {policy:'member', handbook:'ban', staff:'member', appeal:'ban'};
function config_(){
  const p=PropertiesService.getScriptProperties().getProperties();
  if(!/^\d{15,20}$/.test(p.CLIENT_ID)||!p.CLIENT_SECRET||!/^https:\/\/script\.google\.com\/macros\/s\/[\w-]+\/exec$/.test(p.URL)||!/^([a-f0-9]{64})$/.test(p.ROSE_GATE_KEY))throw Error('Configuration');
  return p;
}
function id_(){return (Utilities.getUuid()+Utilities.getUuid()).replace(/-/g,'');}
function locked_(fn){
  const l=LockService.getScriptLock();l.waitLock(5000);
  try{return fn(CacheService.getScriptCache());}finally{l.releaseLock();}
}
function take_(key){return locked_(c=>{const v=c.get(key);c.remove(key);return v;});}
function mac_(body,key){
  return Utilities.computeHmacSha256Signature(body,key).map(b=>(b&255).toString(16).padStart(2,'0')).join('');
}
function doPost(e){
  const key=config_().ROSE_GATE_KEY, data=JSON.parse(e.postData.contents);
  const expected=mac_(data.body,key);
  if(typeof data.mac!=='string'||data.mac.length!==64)throw Error('Denied');
  let diff=0;
  for(let i=0;i<64;i++)diff|=expected.charCodeAt(i)^data.mac.charCodeAt(i);
  if(diff)throw Error('Denied');
  const r=JSON.parse(data.body);
  if(!Number.isInteger(r.time)||Math.abs(Date.now()/1000-r.time)>90||!/^([a-f0-9]{32})$/.test(r.nonce))throw Error('Expired');
  const batch=locked_(c=>{
    if(c.get('n'+r.nonce))throw Error('Replay');
    c.put('n'+r.nonce,'1',200);
    const q=JSON.parse(c.get('queue')||'[]'), out=[], keep=[];
    for(const id of q){
      const raw=c.get('j'+id);
      if(!raw)continue;
      const j=JSON.parse(raw), result=r.results.find(x=>x.id===id);
      if(result){
        c.remove('j'+id);
        c.put('r'+id,result.allow===true?raw:JSON.stringify({denied:result.allow===false,unavailable:result.allow!==false,route:j.route,uid:j.uid,username:j.username,answers:!!j.answers}),90);
      }else{
        keep.push(id);
        if(out.length<8)out.push({id,uid:j.uid,rule:RULES_[j.route]});
      }
    }
    c.put('queue',JSON.stringify(keep),300);
    const audits=[], retained=[];
    const acknowledged=new Set(Array.isArray(r.audit_ack)?r.audit_ack.filter(id=>typeof id==='string'&&/^[a-f0-9]{64}$/.test(id)):[]);
    for(const id of JSON.parse(c.get('audit_queue')||'[]')){
      if(acknowledged.has(id)){c.remove('a'+id);continue;}
      const raw=c.get('a'+id);
      if(!raw)continue;
      retained.push(id);
      if(audits.length<16)audits.push(JSON.parse(raw));
    }
    c.put('audit_queue',JSON.stringify(retained),1800);
    return {jobs:out,audits};
  });
  const body=JSON.stringify({nonce:r.nonce,...batch});
  return ContentService.createTextOutput(JSON.stringify({body,mac:mac_(body,key)})).setMimeType(ContentService.MimeType.JSON);
}
function enqueue_(j){
  const id=id_();
  locked_(c=>{
    const q=JSON.parse(c.get('queue')||'[]');
    if(q.length>=64)throw Error('Busy');
    c.put('j'+id,JSON.stringify(j),120);
    q.push(id);
    c.put('queue',JSON.stringify(q),300);
  });
  return id;
}
function page_(body) {
  return HtmlService.createHtmlOutput('<meta name="referrer" content="no-referrer"><style>'+
    '*{box-sizing:border-box}body{background:radial-gradient(ellipse at 50% 0%,#421d31 0%,#21141f 45%,#160f18 100%);color:#f7e8ee;font:16px/1.65 system-ui,sans-serif;margin:0;min-height:100vh;padding:28px 16px 48px;text-align:center}'+
    '.portal{max-width:580px;margin:5vh auto}.mark{font-size:43px;line-height:1.2}.brand{font:500 clamp(32px,7vw,46px)/1.2 Georgia,serif;letter-spacing:.04em;margin:12px 0;color:#ffe3eb}.rule{height:1px;background:linear-gradient(90deg,transparent,#b96a85,transparent);margin:22px 0}'+
    '.panel{background:#281923;border:1px solid #704052;border-radius:18px;padding:clamp(23px,5vw,42px);box-shadow:0 16px 48px #0e071066}.panel h3{font:500 26px/1.25 Georgia,serif;margin:0 0 18px;color:#f7c7d6}.panel p{color:#e5cfd8;margin:14px 0}'+
    'a{display:inline-block;background:#b94c73;color:#fff;padding:12px 23px;border:1px solid #d38099;border-radius:9px;text-decoration:none;font-weight:600;margin-top:14px}a:hover{background:#cc6186}a:focus-visible{outline:3px solid #f6c8d8;outline-offset:4px}'+
    '</style><main class="portal"><div class="mark" aria-hidden="true">🌹</div><h1 class="brand">Rosehaven</h1><div class="rule"></div><section class="panel">'+body+'</section></main>')
    .setTitle('Rosehaven').addMetaTag('viewport','width=device-width, initial-scale=1');
}
function discord_(path,opts) {
  const r = UrlFetchApp.fetch('https://discord.com/api/v10/'+path,
    Object.assign({muteHttpExceptions:true,followRedirects:false},opts));
  if (r.getResponseCode() !== 200) throw Error('Discord unavailable or access denied');
  return JSON.parse(r.getContentText());
}
const ROSEHAVEN_GUILD_ = '716097476754407476';
function brochureLinks_(p){
  const invite=p.ROSEHAVEN_INVITE||'https://discord.gg/UyAn8W5gtQ';
  if(!/^https:\/\/(discord\.gg\/|discord\.com\/invite\/)[\w-]+$/.test(invite))throw Error('Invalid invite');
  return {invite,policy:p.URL+'?resource=policy',staff:p.URL+'?resource=staff',
    appeal:p.URL+'?resource=appeal',home:p.URL+'?resource=brochure'};
}
function oauthMembership_(token,user){
  // OAuth can verify current membership directly; a denied/unknown response
  // is handled by the existing bot bridge, never treated as approval.
  try{
    const r=UrlFetchApp.fetch('https://discord.com/api/v10/users/@me/guilds/'+ROSEHAVEN_GUILD_+'/member',
      {headers:{Authorization:'Bearer '+token},muteHttpExceptions:true,followRedirects:false});
    const status=r.getResponseCode();
    if(status===404&&JSON.parse(r.getContentText()).code===10007)return false;
    if(status!==200)return null;
    const member=JSON.parse(r.getContentText());
    if(!member.user||member.user.id!==user.id||user.bot===true)return null;
    return member.pending!==true;
  }catch(_){return null;}
}
function view_(p,ticket,ready,publicMode){
  const t=HtmlService.createTemplateFromFile('View');
  t.ticket=ticket||'';
  t.ready=ready===true;
  t.publicMode=publicMode===true;
  t.brochure=brochureLinks_(p);
  t.auditEnabled=!publicMode&&p.ACCESS_AUDIT_ENABLED==='true';
  return t.evaluate().setTitle('Rosehaven').addMetaTag('viewport','width=device-width, initial-scale=1');
}
function doGet(e){
  try{
    const p=config_(), q=e.parameter;
    if(q.error)throw Error();
    if(!q.code&&!q.state){
      const requested=q.resource||'brochure';
      if(requested==='brochure')return view_(p,'',false,true);
      const route=requested==='handbook'?'appeal':requested;
      if(!Object.prototype.hasOwnProperty.call(RULES_,route))throw Error();
      const state=id_();
      CacheService.getScriptCache().put('s'+state,route,600);
      const scope=RULES_[route]==='member'?'identify guilds.members.read':'identify';
      const url='https://discord.com/oauth2/authorize?response_type=code&amp;client_id='+p.CLIENT_ID+'&amp;redirect_uri='+encodeURIComponent(p.URL)+'&amp;scope='+encodeURIComponent(scope)+'&amp;state='+state;
      const title={policy:'Member policies',handbook:'Handbook for banned users',staff:'Staff application',appeal:'Ban appeal'}[route];
      return page_('<h3>'+title+'</h3><p>Rosy checks your Discord ID against Rosehaven’s '+(RULES_[route]==='ban'?'ban list':'current membership')+'.</p>'+(p.ACCESS_AUDIT_ENABLED==='true'?'<p>For security, Rosehaven records your verified Discord ID, access decision, browser, language, timezone and a site-specific browser identifier; when enabled, the security endpoint also receives your network IP address and stores a keyed hash.</p>':'')+'<a target="_top" rel="noreferrer" href="'+url+'">Continue with Discord</a>');
    }
    if(!q.code||!/^([a-f0-9]{64})$/.test(q.state))throw Error();
    const savedRoute=take_('s'+q.state);
    if(!savedRoute)throw Error();
    const route=savedRoute==='handbook'?'appeal':savedRoute;
    const token=discord_('oauth2/token',{method:'post',contentType:'application/x-www-form-urlencoded',payload:{client_id:p.CLIENT_ID,client_secret:p.CLIENT_SECRET,grant_type:'authorization_code',code:q.code,redirect_uri:p.URL}});
    const user=discord_('users/@me',{headers:{Authorization:'Bearer '+token.access_token}});
    const uid=user.id;
    if(typeof uid!=='string'||!/^\d{15,20}$/.test(uid))throw Error();
    const job={uid,route,username:user.username};
    const direct=RULES_[route]==='member'?oauthMembership_(token.access_token,user):null;
    if(direct===true||direct===false){
      const ticket=id_();
      locked_(c=>c.put('r'+ticket,JSON.stringify(direct?job:{...job,denied:true}),120));
      console.info('Rosehaven: direct OAuth membership verification complete');
      return view_(p,ticket,true,false);
    }
    return view_(p,enqueue_(job),false,false);
  }catch(_){return page_('Verification unavailable. Reopen the original link to try again.');}
}
function readResult(ticket,clientInfo){
  try{return readResult_(ticket,clientInfo);}catch(err){
    const reference=String(err && err.message || '');
    if(/^RH-FORM-(?:OPEN|CONFIG|SCHEMA|ROLEMAP|TYPE-[A-Z_]+|REDACTION|CACHE|INTAKE|CHANGED)$/.test(reference)){
      console.warn('Rosehaven form error: '+reference);
      return {unavailable:true,reference};
    }
    return {unavailable:true};
  }
}
function readResult_(ticket,clientInfo){
  if(typeof ticket!=='string'||!/^[a-f0-9]{64}$/.test(ticket))return {unavailable:true};
  const raw=take_('r'+ticket);
  if(!raw)return {wait:true};
  const j=JSON.parse(raw),p=config_();
  const security=auditAccess_(j,p,clientInfo,ticket);
  const withSecurity=result=>security?{...result,security}:result;
  if(j.unavailable)return withSecurity({unavailable:true});
  if(j.denied){
    const links=brochureLinks_(p);
    return withSecurity({deny:true,invite:links.invite,retry:p.URL+'?resource='+j.route,banOnly:RULES_[j.route]==='ban',memberPolicy:links.policy,brochure:links.home});
  }
  if(j.route==='policy'||j.route==='handbook'){
    return withSecurity({document:privateDocument_(j.route,p)});
  }
  return withSecurity(formResult_(j,p));
}
function form_(route,p){
  const id=route==='appeal'?(p.APPEAL_FORM_ID||'19J3WlAJX6S9atB0wX4qtURYLyhY1dTMNIKCG705rb9E'):p.STAFF_FORM_ID;
  if(!id)throw Error('Form unavailable');
  return FormApp.openById(id);
}
// Recruitment's existing role/section mapping, independent of Google page routing.
const STAFF_ROUTES_=[
  {id:'knight',choice:/^knight\b/i,section:/moderator questions|knights? questions/i},
  {id:'emissary',choice:/^emissary\b/i,section:/partner manager questions|emissar(y|ies) questions/i},
  {id:'steward',choice:/^steward\b/i,section:/event host questions|stewards? questions/i},
  {id:'advocate',choice:/^common advocate\b/i,section:/union representative questions|common advocates? questions/i},
  {id:'freeform',choice:/^(magister|freeform rp|freeform roleplay)\b/i,section:/freeform roleplay staff|freeform rp staff/i},
  {id:'aevernaught',choice:/^(aevermagi|aevernaught)\b/i,section:/aevernaught roleplay staff|aevernaught rp staff/i}
];
function staffNormalize_(v){return String(v||'').toLowerCase().replace(/æ/g,'ae').trim();}
function staffChoiceRole_(v){const r=STAFF_ROUTES_.find(r=>r.choice.test(staffNormalize_(v)));return r?r.id:'';}
function staffSectionRole_(v){const r=STAFF_ROUTES_.find(r=>r.section.test(staffNormalize_(v)));return r?r.id:'';}
function staffSelectedRoles_(sections,answers){
  const roles=new Set();
  for(const f of sections[0].fields){
    if(!f.staffRolePicker)continue;
    const v=answers[f.id], selected=Array.isArray(v)?v:[v];
    for(const c of f.choices)if(c.staffRole&&selected.includes(c.value))roles.add(c.staffRole);
  }
  return roles;
}
function schema_(form,route){
  const staff=route==='staff';
  const sections=[{id:'start',title:form.getTitle(),help:form.getDescription(),fields:[],next:'next'}];
  const T=FormApp.ItemType;
  function destination(item){
    const nav=item.getPageNavigationType();
    if(nav===FormApp.PageNavigationType.SUBMIT)return 'submit';
    if(nav===FormApp.PageNavigationType.RESTART)return 'start';
    if(nav===FormApp.PageNavigationType.GO_TO_PAGE){
      const page=typeof item.getGotoPage==='function'?item.getGotoPage():item.getGoToPage();
      if(!page)throw Error('RH-FORM-SCHEMA');
      return String(page.getId());
    }
    return 'next';
  }
  for(const item of form.getItems()){
    const type=item.getType(), title=item.getTitle();
    let section=sections[sections.length-1];
    if(type===T.PAGE_BREAK){
      const b=item.asPageBreakItem();
      section.next=staff?'next':destination(b);
      sections.push({id:String(item.getId()),title,help:item.getHelpText(),fields:[],next:'next',...(staff?{staffRole:staffSectionRole_(title)}:{})});
      continue;
    }
    if(type===T.SECTION_HEADER){
      section.fields.push({kind:'heading',title,help:item.getHelpText()});continue;
    }
    if(type===T.IMAGE||type===T.VIDEO)continue;
    const adapters={TEXT:'asTextItem',PARAGRAPH_TEXT:'asParagraphTextItem',MULTIPLE_CHOICE:'asMultipleChoiceItem',LIST:'asListItem',CHECKBOX:'asCheckboxItem',SCALE:'asScaleItem',DATE:'asDateItem',TIME:'asTimeItem'};
    const kind=String(type), method=adapters[kind];
    if(!method)throw Error('RH-FORM-TYPE-'+kind);
    const a=item[method](), f={id:String(item.getId()),title,help:item.getHelpText(),required:a.isRequired(),kind};
    if(/discord.*(username|user name|handle|tag|user.?id|name|id)/i.test(title)||/^(your )?(discord )?(user ?id|user ?name)$/i.test(title)){
      f.kind='identity';f.identity=/\bid\b|userid/i.test(title)?'uid':'username';
    }else if(['MULTIPLE_CHOICE','LIST','CHECKBOX'].includes(kind)){
      f.choices=a.getChoices().map(c=>({value:c.getValue(),next:!staff&&(kind==='MULTIPLE_CHOICE'||kind==='LIST')?destination(c):'next'}));
      f.other=typeof a.hasOtherOption==='function'&&a.hasOtherOption();
    }else if(kind==='SCALE'){
      f.choices=Array.from({length:a.getUpperBound()-a.getLowerBound()+1},(_,i)=>({value:String(i+a.getLowerBound()),next:'next'}));
    }
    if(staff&&section===sections[0]&&f.choices&&/^apply for the position below/i.test(staffNormalize_(title))){
      f.choices.forEach(c=>{c.staffRole=staffChoiceRole_(c.value);});
      const count=f.choices.filter(c=>c.staffRole).length;
      if(count){
        f.staffRolePicker=true;
        if(count>1&&count===f.choices.length)f.kind='CHECKBOX';
      }
    }
    section.fields.push(f);
  }
  if(staff){
    if(!sections[0].fields.some(f=>f.staffRolePicker))throw Error('RH-FORM-ROLEMAP');
    sections[0].staffRouting=true;
  }
  return sections;
}
function formResult_(j,p){
  let form,sections;
  try{form=form_(j.route,p);}catch(_){throw Error('RH-FORM-OPEN');}
  try{sections=schema_(form,j.route);}catch(err){
    if(/^RH-FORM-(?:TYPE-[A-Z_]+|ROLEMAP)$/.test(String(err.message)))throw err;
    throw Error('RH-FORM-SCHEMA');
  }
  if(j.answers){
    if(JSON.stringify(sections)!==j.schema)throw Error('RH-FORM-CHANGED');
    const values=validated_(sections,j,j.answers);
    const items=form.getItems(), records=items.filter(i=>Object.prototype.hasOwnProperty.call(values,String(i.getId()))).map(i=>({getItem:()=>i,getResponse:()=>values[String(i.getId())]}));
    const response={getId:()=>j.submissionId,getTimestamp:()=>new Date(),getItemResponses:()=>records,verifiedId:j.uid,verifiedUsername:j.username};
    const book=SpreadsheetApp.openById(p.INTAKE_SHEET_ID);
    const sheet=book.getSheetByName(j.route);
    if(!sheet)throw Error('RH-FORM-INTAKE');
    const row=locked_(()=>{
      sheet.appendRow([new Date(),j.submissionId,'Discord '+j.uid,'Username '+j.username,'Pending delivery',JSON.stringify(values)]);
      SpreadsheetApp.flush();
      return sheet.getLastRow();
    });
    try{
      if(j.route==='appeal')appealHandler_({response,source:form,verifiedId:j.uid,verifiedUsername:j.username});
      else recruitmentHandler_(response,form);
      sheet.getRange(row,5).setValue('Delivered');
      return {saved:true};
    }catch(_){
      // Do not auto-retry an ambiguous webhook failure; it can duplicate threads.
      sheet.getRange(row,5).setValue('Review delivery manually');
      return {saved:true,review:true};
    }
  }
  if(!p.INTAKE_SHEET_ID||!p[j.route.toUpperCase()+'_WEBHOOK_URL'])throw Error('RH-FORM-CONFIG');
  const token=id_();
  const publicSections=publicSchema_(sections,p);
  if(j.route==='staff'){
    publicSections.forEach((section,i)=>section.fields.forEach((f,k)=>{
      const original=sections[i].fields[k];
      if(original.staffRolePicker&&f.choices){
        f.choices.forEach((c,n)=>{c.staffRole=original.choices[n].staffRole||'';});
      }
    }));
  }
  if(containsPrivateReference_(JSON.stringify(publicSections),privateIds_(p)))throw Error('RH-FORM-REDACTION');
  const payload=JSON.stringify({...j,schema:JSON.stringify(sections)});
  if(Utilities.newBlob(payload).getBytes().length>90000)throw Error('RH-FORM-CACHE');
  CacheService.getScriptCache().put('f'+token,payload,3600);
  const result={sections:publicSections,token,uid:j.uid,username:j.username};
  if(j.route==='appeal'){
    result.appeal=true;
    try{result.appealPolicy=appealPolicy_(p);}catch(_){
      result.appealPolicyUnavailable=true;
      console.warn('Rosehaven appeal policy unavailable; form remains accessible');
    }
  }
  return result;
}
// Only agreed public policy tabs are included in an appeal response.
// The source document may also contain internal staff manuals.
function appealPolicy_(p){
  const doc=privateDocument_('handbook',p);
  const names=(p.APPEAL_POLICY_TABS||'TOS,Policies,Union & Member Rights')
    .split(',').map(s=>s.trim().toLowerCase()).filter(Boolean);
  const tabs=doc.tabs.filter(t=>names.includes(String(t.title).trim().toLowerCase()));
  if(!tabs.length)throw Error('No public appeal policy tabs configured');
  return {title:'Rosehaven Policies',tabs};
}
function validated_(sections,j,answers){
  if(!answers||typeof answers!=='object'||Array.isArray(answers))throw Error('Invalid');
  const out={}, scanned=new Set();
  const staff=j.route==='staff'&&sections[0].staffRouting;
  const roles=staff?staffSelectedRoles_(sections,answers):null;
  if(staff&&!roles.size)throw Error('Select at least one staff position');
  let idx=0;
  while(idx<sections.length){
    if(idx<0||scanned.has(idx))throw Error('Form navigation');
    scanned.add(idx);
    const section=sections[idx];
    if(staff&&section.staffRole&&!roles.has(section.staffRole)){idx++;continue;}
    let next=staff?'next':section.next;
    for(const f of section.fields){
      if(f.kind==='heading')continue;
      const v=f.kind==='identity'?j[f.identity]:answers[f.id], choice=f.choices;
      if(v===undefined||v===''||(Array.isArray(v)&&v.length===0)){
        if(f.required)throw Error('Missing answer');
        continue;
      }
      const multiple=f.kind==='CHECKBOX';
      if(multiple?!Array.isArray(v):typeof v!=='string')throw Error('Invalid answer');
      const list=multiple?v:[v];
      if(list.some(x=>typeof x!=='string'||!x.trim()||x.length>4000)||new Set(list).size!==list.length)throw Error('Invalid answer');
      if(choice){
        const unknown=list.filter(x=>!choice.some(c=>c.value===x));
        if(unknown.length&&(!f.other||unknown.length>1))throw Error('Invalid selection');
        if(!multiple){const c=choice.find(c=>c.value===v);if(c&&c.next!=='next')next=c.next;}
      }
      out[f.id]=v;
    }
    if(next==='submit')break;
    if(next==='next')idx++;
    else idx=sections.findIndex(s=>s.id===next);
    if(idx<0)throw Error('Invalid destination');
  }
  return out;
}
function sendAnswers(token,answers){
  try{return sendAnswers_(token,answers);}catch(_){throw Error('Submission could not be accepted. Reopen the original link and try again.');}
}
function sendAnswers_(token,answers){
  if(typeof token!=='string'||!/^[0-9a-f]{64}$/.test(token))throw Error('Invalid');
  const raw=take_('f'+token);
  if(!raw||JSON.stringify(answers).length>30000)throw Error('Invalid');
  const j=JSON.parse(raw);
  const schema=JSON.parse(j.schema);
  const selected=validated_(schema,j,decodeAnswers_(schema,answers));
  const job={...j,answers:selected,submissionId:token};
  if(Utilities.newBlob(JSON.stringify(job)).getBytes().length>90000)throw Error('Response too large');
  return enqueue_(job);
}
