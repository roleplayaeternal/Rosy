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
  const jobs=locked_(c=>{
    if(c.get('n'+r.nonce))throw Error('Replay');
    c.put('n'+r.nonce,'1',200);
    const q=JSON.parse(c.get('queue')||'[]'), out=[], keep=[];
    for(const id of q){
      const raw=c.get('j'+id);
      if(!raw)continue;
      const j=JSON.parse(raw), result=r.results.find(x=>x.id===id);
      if(result){
        c.remove('j'+id);
        c.put('r'+id,result.allow===true?raw:JSON.stringify({denied:result.allow===false,unavailable:result.allow!==false,route:j.route}),90);
      }else{
        keep.push(id);
        if(out.length<8)out.push({id,uid:j.uid,rule:RULES_[j.route]});
      }
    }
    c.put('queue',JSON.stringify(keep),300);
    return out;
  });
  const body=JSON.stringify({nonce:r.nonce,jobs});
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
  return HtmlService.createHtmlOutput('<meta name="referrer" content="no-referrer"><style>body{background:#18151c;color:#faf4f0;font:17px/1.6 system-ui;margin:4vh auto;width:94%;text-align:center}a{display:inline-block;background:#5865f2;color:white;padding:10px 22px;border-radius:8px;text-decoration:none}iframe{border:0;width:100%;height:75vh}</style><h2>Rosehaven</h2>'+body)
    .setTitle('Rosehaven').addMetaTag('viewport','width=device-width, initial-scale=1');
}
function discord_(path,opts) {
  const r = UrlFetchApp.fetch('https://discord.com/api/v10/'+path,
    Object.assign({muteHttpExceptions:true,followRedirects:false},opts));
  if (r.getResponseCode() !== 200) throw Error('Discord unavailable or access denied');
  return JSON.parse(r.getContentText());
}
function doGet(e){
  try{
    const p=config_(), q=e.parameter;
    if(q.error)throw Error();
    if(!q.code&&!q.state){
      const route=q.resource||'handbook';
      if(!Object.prototype.hasOwnProperty.call(RULES_,route))throw Error();
      const state=id_();
      CacheService.getScriptCache().put('s'+state,route,600);
      const url='https://discord.com/oauth2/authorize?response_type=code&amp;client_id='+p.CLIENT_ID+'&amp;redirect_uri='+encodeURIComponent(p.URL)+'&amp;scope=identify&amp;state='+state;
      const title={policy:'Member policies',handbook:'Handbook for banned users',staff:'Staff application',appeal:'Ban appeal'}[route];
      return page_('<h3>'+title+'</h3><p>Rosy checks your Discord ID against Rosehaven’s '+(RULES_[route]==='ban'?'ban list':'current membership')+'.</p><a target="_top" rel="noreferrer" href="'+url+'">Continue with Discord</a>');
    }
    if(!q.code||!/^([a-f0-9]{64})$/.test(q.state))throw Error();
    const route=take_('s'+q.state);
    if(!route)throw Error();
    const token=discord_('oauth2/token',{method:'post',contentType:'application/x-www-form-urlencoded',payload:{client_id:p.CLIENT_ID,client_secret:p.CLIENT_SECRET,grant_type:'authorization_code',code:q.code,redirect_uri:p.URL}});
    const user=discord_('users/@me',{headers:{Authorization:'Bearer '+token.access_token}});
    const uid=user.id;
    if(typeof uid!=='string'||!/^\d{15,20}$/.test(uid))throw Error();
    const t=HtmlService.createTemplateFromFile('View');
    t.ticket=enqueue_({uid,route,username:user.username});
    return t.evaluate().setTitle('Rosehaven').addMetaTag('viewport','width=device-width, initial-scale=1');
  }catch(_){return page_('Verification unavailable. Reopen the original link to try again.');}
}
function readResult(ticket){
  if(typeof ticket!=='string'||!/^[a-f0-9]{64}$/.test(ticket))return {deny:true};
  const raw=take_('r'+ticket);
  if(!raw)return {wait:true};
  const j=JSON.parse(raw),p=config_();
  if(j.unavailable)return {unavailable:true};
  if(j.denied){
    const invite=p.ROSEHAVEN_INVITE||'https://discord.gg/UyAn8W5gtQ';
    if(!/^https:\/\/(discord\.gg\/|discord\.com\/invite\/)[\w-]+$/.test(invite))throw Error('Invalid invite');
    return {deny:true,invite,retry:p.URL+'?resource='+j.route,banOnly:RULES_[j.route]==='ban',memberPolicy:p.URL+'?resource=policy'};
  }
  if(j.route==='policy'||j.route==='handbook'){
    const doc=j.route==='policy'?p.POLICY_ID:(p.HANDBOOK_ID||'1W5A4gzp_7aV9M6oM8DfZ-KLFdozRMqeTIV4-t4B-0f0');
    return {pdf:Utilities.base64Encode(DriveApp.getFileById(doc).getAs('application/pdf').getBytes())};
  }
  return formResult_(j,p);
}
function form_(route,p){
  const id=route==='appeal'?(p.APPEAL_FORM_ID||'19J3WlAJX6S9atB0wX4qtURYLyhY1dTMNIKCG705rb9E'):p.STAFF_FORM_ID;
  if(!id)throw Error('Form unavailable');
  return FormApp.openById(id);
}
function schema_(form){
  const sections=[{id:'start',title:form.getTitle(),help:form.getDescription(),fields:[],next:'next'}];
  const T=FormApp.ItemType;
  function destination(item){
    const nav=item.getPageNavigationType();
    if(nav===FormApp.PageNavigationType.SUBMIT)return 'submit';
    if(nav===FormApp.PageNavigationType.RESTART)return 'start';
    if(nav===FormApp.PageNavigationType.GO_TO_PAGE)return String(item.getGoToPage().getId());
    return 'next';
  }
  for(const item of form.getItems()){
    const type=item.getType(), title=item.getTitle();
    let section=sections[sections.length-1];
    if(type===T.PAGE_BREAK){
      const b=item.asPageBreakItem();
      section.next=destination(b);
      sections.push({id:String(item.getId()),title,help:item.getHelpText(),fields:[],next:'next'});
      continue;
    }
    if(type===T.SECTION_HEADER){
      section.fields.push({kind:'heading',title,help:item.getHelpText()});continue;
    }
    if(type===T.IMAGE||type===T.VIDEO)continue;
    const adapters={TEXT:'asTextItem',PARAGRAPH_TEXT:'asParagraphTextItem',MULTIPLE_CHOICE:'asMultipleChoiceItem',LIST:'asListItem',CHECKBOX:'asCheckboxItem',SCALE:'asScaleItem',DATE:'asDateItem',TIME:'asTimeItem'};
    const kind=String(type), method=adapters[kind];
    if(!method)throw Error('Unsupported form item '+kind);
    const a=item[method](), f={id:String(item.getId()),title,help:item.getHelpText(),required:a.isRequired(),kind};
    if(/discord.*(username|user name|handle|tag|user.?id|name|id)/i.test(title)||/^(your )?(discord )?(user ?id|user ?name)$/i.test(title)){
      f.kind='identity';f.identity=/\bid\b|userid/i.test(title)?'uid':'username';
    }else if(['MULTIPLE_CHOICE','LIST','CHECKBOX'].includes(kind)){
      f.choices=a.getChoices().map(c=>({value:c.getValue(),next:kind==='MULTIPLE_CHOICE'||kind==='LIST'?destination(c):'next'}));
      f.other=typeof a.hasOtherOption==='function'&&a.hasOtherOption();
    }else if(kind==='SCALE'){
      f.choices=Array.from({length:a.getUpperBound()-a.getLowerBound()+1},(_,i)=>({value:String(i+a.getLowerBound()),next:'next'}));
    }
    section.fields.push(f);
  }
  return sections;
}
function formResult_(j,p){
  const form=form_(j.route,p), sections=schema_(form);
  if(j.answers){
    if(JSON.stringify(sections)!==j.schema)throw Error('Questions changed');
    const values=validated_(sections,j,j.answers);
    const items=form.getItems(), records=items.filter(i=>Object.prototype.hasOwnProperty.call(values,String(i.getId()))).map(i=>({getItem:()=>i,getResponse:()=>values[String(i.getId())]}));
    const response={getId:()=>j.submissionId,getTimestamp:()=>new Date(),getItemResponses:()=>records,verifiedId:j.uid,verifiedUsername:j.username};
    const book=SpreadsheetApp.openById(p.INTAKE_SHEET_ID);
    const sheet=book.getSheetByName(j.route);
    if(!sheet)throw Error('Missing private intake tab');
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
  if(!p.INTAKE_SHEET_ID||!p[j.route.toUpperCase()+'_WEBHOOK_URL'])throw Error('Form unavailable');
  const token=id_();
  CacheService.getScriptCache().put('f'+token,JSON.stringify({...j,schema:JSON.stringify(sections)}),3600);
  return {sections,token,uid:j.uid,username:j.username};
}
function validated_(sections,j,answers){
  if(!answers||typeof answers!=='object'||Array.isArray(answers))throw Error('Invalid');
  const out={}, scanned=new Set();
  let idx=0;
  while(idx<sections.length){
    if(idx<0||scanned.has(idx))throw Error('Form navigation');
    scanned.add(idx);
    const section=sections[idx];let next=section.next;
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
  if(typeof token!=='string'||!/^[0-9a-f]{64}$/.test(token))throw Error('Invalid');
  const raw=take_('f'+token);
  if(!raw||JSON.stringify(answers).length>30000)throw Error('Invalid');
  const j=JSON.parse(raw);
  const selected=validated_(JSON.parse(j.schema),j,answers);
  const job={...j,answers:selected,submissionId:token};
  if(Utilities.newBlob(JSON.stringify(job)).getBytes().length>90000)throw Error('Response too large');
  return enqueue_(job);
}
