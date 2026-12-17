// Only private (underscore-suffixed) Apps Script functions. Never return the
// source ID, Drive metadata, original HTML/PDF, or untrusted HTML to the client.
const DEFAULT_HANDBOOK_ = '1W5A4gzp_7aV9M6oM8DfZ-KLFdozRMqeTIV4-t4B-0f0';
const DEFAULT_APPEAL_FORM_ = '19J3WlAJX6S9atB0wX4qtURYLyhY1dTMNIKCG705rb9E';
function privateIds_(p) {
  return [p.POLICY_ID, p.HANDBOOK_ID || DEFAULT_HANDBOOK_, p.STAFF_FORM_ID,
          p.APPEAL_FORM_ID || DEFAULT_APPEAL_FORM_, p.INTAKE_SHEET_ID]
    .filter(x => typeof x === 'string' && /^[\w-]{15,}$/.test(x));
}
function containsPrivateReference_(value, ids) {
  let s = String(value || '');
  // Check encoded redirect/query URLs as well as literal URLs.
  for (let i = 0; i < 4; i++) {
    const decoded = s.replace(/%([\da-f]{2})/gi, (_, x) => String.fromCharCode(parseInt(x, 16)));
    if (decoded === s) break;
    s = decoded;
  }
  return ids.some(id => s.includes(id)) ||
    /(?:docs\.google\.com|drive\.google\.com|drive\.usercontent\.google\.com|drive\.googleusercontent\.com|forms\.gle|goo\.gl\/forms)(?:\b|\/)/i.test(s);
}
function privateText_(value, ids) {
  const s = String(value == null ? '' : value);
  if (!containsPrivateReference_(s, ids)) return s;
  // Redact whole URL-like tokens so a redirect or escaped ID is not retained.
  let result = s.replace(/\S+/g, token => containsPrivateReference_(token, ids) ? '[Private link]' : token);
  // Defense in depth if an address is unexpectedly split across whitespace.
  if (containsPrivateReference_(result, ids)) return '[Private reference removed]';
  return result;
}
function safeDiscordLink_(href, ids) {
  if (typeof href !== 'string' || containsPrivateReference_(href, ids)) return '';
  // Do not deliver direct Discord channel links to the reader.
  return /^https:\/\/(?:discord\.com\/invite\/[\w-]+|discord\.gg\/[\w-]+)$/.test(href) ? href : '';
}
function stripChannelRefs_(v){
  return String(v||'')
    .replace(/\[([^\]\n]+)\]\(<?https:\/\/(?:www\.|canary\.|ptb\.)?discord(?:app)?\.com\/channels\/[^\s>)]+>?\)/gi,'$1')
    .replace(/<?https:\/\/(?:www\.|canary\.|ptb\.)?discord(?:app)?\.com\/channels\/[^\s>)]+>?/gi,'')
    .replace(/<#\d+>/g,'');
}
function paragraphView_(paragraph,ids,lists) {
  const elements=paragraph.elements||[];
  const fullText=elements.map(e=>e.textRun?e.textRun.content||'':'').join('').replace(/\n$/,'');
  const cleaned=stripChannelRefs_(privateText_(fullText,ids));
  let runs=[];
  if(cleaned!==fullText)runs=[{kind:'text',text:cleaned}];
  else for(const e of elements){
    if(e.textRun){
      const style=e.textRun.textStyle||{};
      const run={kind:'text',text:stripChannelRefs_(privateText_(e.textRun.content||'',ids))};
      if(style.bold)run.bold=true;
      if(style.italic)run.italic=true;
      if(style.underline)run.underline=true;
      if(style.strikethrough)run.strike=true;
      const link=safeDiscordLink_(style.link&&style.link.url,ids);
      if(link)run.href=link;
      runs.push(run);
    }else if(e.inlineObjectElement){
      runs.push({kind:'text',text:' [Image or embedded object omitted] ',italic:true});
    }else if(e.footnoteReference){
      runs.push({kind:'text',text:' [Footnote] ',italic:true});
    }else if(e.horizontalRule||e.pageBreak||e.columnBreak){
      runs.push({kind:'text',text:' ——— '});
    }else{
      const name=e.person&&e.person.personProperties&&e.person.personProperties.name;
      runs.push({kind:'text',text:name?privateText_(name,ids):' [Embedded item omitted] ',italic:true});
    }
  }
  if(runs.length)runs[runs.length-1].text=runs[runs.length-1].text.replace(/\n$/,'');
  const style=paragraph.paragraphStyle||{}, bullet=paragraph.bullet;
  if(bullet){
    const level=Math.min(Math.max(bullet.nestingLevel||0,0),8);
    const list=lists[bullet.listId], levels=list&&list.listProperties&&list.listProperties.nestingLevels||[];
    return {kind:'list',runs,level,numbered:!!(levels[level]&&levels[level].glyphType&&levels[level].glyphType!=='GLYPH_TYPE_UNSPECIFIED'&&levels[level].glyphType!=='NONE')};
  }
  return {kind:'paragraph',runs,heading:style.namedStyleType||'NORMAL_TEXT'};
}
function documentBlocks_(content,ids,lists){
  const blocks=[];
  for(const item of content||[]){
    if(item.paragraph)blocks.push(paragraphView_(item.paragraph,ids,lists));
    else if(item.table){
      const rows=(item.table.tableRows||[]).map(row=>(row.tableCells||[]).map(cell=>documentBlocks_(cell.content,ids,lists)));
      blocks.push({kind:'table',rows});
    }else if(item.tableOfContents||item.sectionBreak){
      // The browser generates its own contents navigation from headings.
      continue;
    }else blocks.push({kind:'paragraph',runs:[{kind:'text',text:'[Embedded item omitted]',italic:true}]});
  }
  return blocks;
}
function privateDocument_(route,p) {
  const id=route==='policy'?p.POLICY_ID:(p.HANDBOOK_ID||DEFAULT_HANDBOOK_);
  if(!/^[\w-]{15,}$/.test(id||''))throw Error('Resource unavailable');
  // The advanced Docs service is restricted to documents.readonly in the manifest.
  const doc=Docs.Documents.get(id,{includeTabsContent:true,suggestionsViewMode:'PREVIEW_WITHOUT_SUGGESTIONS'});
  const ids=privateIds_(p),tabs=[];
  function visit(tab,depth){
    const d=tab.documentTab;
    if(!d)throw Error('Resource unavailable');
    const lists=d.lists||{},blocks=[];
    const addSegments=(segments,label)=>{
      const entries=Object.values(segments||{});
      if(entries.length) {
        blocks.push({kind:'paragraph',heading:'HEADING3',runs:[{kind:'text',text:label}]});
        entries.forEach(entry=>blocks.push(...documentBlocks_(entry.content,ids,lists)));
      }
    };
    addSegments(d.headers,'Header');
    blocks.push(...documentBlocks_(d.body&&d.body.content,ids,lists));
    addSegments(d.footnotes,'Footnotes');
    addSegments(d.footers,'Footer');
    tabs.push({title:privateText_(tab.tabProperties&&tab.tabProperties.title,ids),depth,blocks});
    (tab.childTabs||[]).forEach(child=>visit(child,depth+1));
  }
  (doc.tabs||[]).forEach(tab=>visit(tab,0));
  if(!tabs.length)throw Error('Resource unavailable');
  const result={title:route==='policy'?'Rosehaven Member Policies':'Rosehaven Policy Handbook',tabs};
  // Never serialize anything containing a configured source ID or Google link.
  if(containsPrivateReference_(JSON.stringify(result),ids))throw Error('Resource unavailable');
  return result;
}
function publicSchema_(sections,p){
  const ids=privateIds_(p);
  return sections.map(s=>({...s,title:privateText_(s.title,ids),help:privateText_(s.help,ids),fields:s.fields.map(f=>{
    const out={...f,title:privateText_(f.title,ids),help:privateText_(f.help,ids)};
    if(f.choices)out.choices=f.choices.map((c,i)=>({value:'choice:'+i,label:privateText_(c.value,ids),next:c.next}));
    return out;
  })}));
}
function decodeAnswers_(sections,answers){
  if(!answers||typeof answers!=='object'||Array.isArray(answers))throw Error('Invalid');
  const decoded=Object.create(null);
  for(const s of sections)for(const f of s.fields){
    if(!Object.prototype.hasOwnProperty.call(answers,f.id))continue;
    const v=answers[f.id];
    if(!f.choices){decoded[f.id]=v;continue;}
    const one=x=>{
      if(typeof x!=='string')throw Error('Invalid selection');
      if(x==='')return '';
      if(/^choice:(0|[1-9]\d*)$/.test(x)){
        const c=f.choices[Number(x.slice(7))];
        if(c)return c.value;
      }
      if(f.other&&x.startsWith('other:')&&x.length>6)return x.slice(6);
      throw Error('Invalid selection');
    };
    decoded[f.id]=Array.isArray(v)?v.map(one):one(v);
  }
  return decoded;
}
function auditAccess_(j,p,clientInfo,ticket){
  if(p.ACCESS_AUDIT_ENABLED!=='true'||!j.uid)return null;
  try{
    const info=clientInfo&&typeof clientInfo==='object'?clientInfo:{};
    const limited=(v,n)=>typeof v==='string'?v.slice(0,n).replace(/[\u0000-\u001f\u007f]/g,' '):'';
    // User and route are server-authenticated. Browser data is client supplied.
    const event={id:ticket,uid:j.uid,username:limited(j.username,80),at:Math.floor(Date.now()/1000),
      route:j.route,decision:j.unavailable?'unavailable':j.denied?'denied':'approved',
      action:j.answers?'submit':'view',userAgent:limited(info.userAgent,300),
      language:limited(info.language,40),timezone:limited(info.timezone,80),
      browserId:typeof info.browserId==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(info.browserId)?info.browserId:''};
    // Bounded, short-lived retry queue. The only long-lived records are Rosy's files.
    locked_(c=>{
      const q=JSON.parse(c.get('audit_queue')||'[]').filter(id=>c.get('a'+id));
      if(!q.includes(ticket)&&q.length<384){
        c.put('a'+ticket,JSON.stringify(event),1800);
        q.push(ticket);
      }
      c.put('audit_queue',JSON.stringify(q),1800);
    });
    const endpoint=p.ROSE_AUDIT_ENDPOINT_URL||'';
    // Direct browser POST, never an Apps Script UrlFetch (which would see Google's IP).
    if(/^https:\/\/[a-z0-9.-]+(?::443)?\/rosehaven\/visit$/i.test(endpoint)){
      const body=JSON.stringify(event);
      return {endpoint,body,mac:mac_('rose-audit-v1:'+body,p.ROSE_GATE_KEY)};
    }
  }catch(_){
    // Audit outages must not prevent authorized access.
  }
  return null;
}
