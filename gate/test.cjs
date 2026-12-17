const fs=require('fs'),vm=require('vm'),assert=require('assert'),crypto=require('crypto');
const m=new Map(),key='a'.repeat(64),mac=b=>crypto.createHmac('sha256',key).update(b).digest('hex');
const ctx={PropertiesService:{getScriptProperties:()=>({getProperties:()=>({CLIENT_ID:'1'.repeat(18),CLIENT_SECRET:'x',URL:'https://script.google.com/macros/s/test/exec',ROSE_GATE_KEY:key})})},
Utilities:{getUuid:crypto.randomUUID,computeHmacSha256Signature:b=>Array.from(Buffer.from(mac(b),'hex')),newBlob:s=>({getBytes:()=>Buffer.from(s)})},
ContentService:{MimeType:{},createTextOutput:v=>({setMimeType:()=>JSON.parse(v)})},
LockService:{getScriptLock:()=>({waitLock(){},releaseLock(){}})},
CacheService:{getScriptCache:()=>({get:k=>m.get(k)||null,put:(k,v)=>m.set(k,v),remove:k=>m.delete(k)})}};
vm.createContext(ctx);
for(const f of ['Code.gs','Appeals.gs','Recruitment.gs'])vm.runInContext(fs.readFileSync(__dirname+'/'+f,'utf8'),ctx);
function post(results=[]){
 const body=JSON.stringify({nonce:crypto.randomBytes(16).toString('hex'),time:Math.floor(Date.now()/1000),results});
 const call=s=>ctx.doPost({postData:{contents:JSON.stringify({body,mac:s})}});
 assert.throws(()=>call('0'.repeat(64)));const r=call(mac(body));assert.throws(()=>call(mac(body)));assert.equal(r.mac,mac(r.body));return JSON.parse(r.body).jobs
}
for(const route of ['staff','appeal','policy','handbook']){
 const id=ctx.enqueue_({uid:'123',route});assert.equal(post()[0].rule,['staff','policy'].includes(route)?'member':'ban');
 post([{id,allow:false}]);assert(ctx.readResult(id).deny);assert(ctx.readResult(id).wait);
}
const schema=[{id:'start',next:'next',fields:[{id:'id',kind:'identity',identity:'uid',required:true},{id:'route',kind:'MULTIPLE_CHOICE',required:true,choices:[{value:'a',next:'a'},{value:'b',next:'b'}]}]},{id:'a',next:'submit',fields:[{id:'a1',kind:'TEXT',required:true}]},{id:'b',next:'submit',fields:[{id:'b1',kind:'CHECKBOX',required:true,choices:[{value:'yes',next:'next'}]}]}];
const j={uid:'verified',username:'name',route:'appeal',schema:JSON.stringify(schema)};
assert.throws(()=>ctx.validated_(schema,j,{route:'a'}));
assert.throws(()=>ctx.validated_(schema,j,{route:'b',b1:['no']}));
const out=ctx.validated_(schema,j,{route:'a',id:'spoof',a1:'answer',b1:['yes']});
assert.equal(out.id,'verified');assert.equal(out.a1,'answer');assert(!out.b1);
const token='b'.repeat(64);m.set('f'+token,JSON.stringify(j));const id=ctx.sendAnswers(token,{route:'a',a1:'answer'});assert.throws(()=>ctx.sendAnswers(token,{}));assert.equal(post()[0].id,id);
console.log('Bridge, form branching and verified identity tests passed');
