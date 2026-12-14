// Read signed bytes with Pi's own pinned reader. Never scrape its CLI preview.
import { pathToFileURL } from 'node:url';
import { join, basename } from 'node:path';
import { existsSync, readFileSync } from 'node:fs';
import { strict as assert } from 'node:assert';
const [dist, repo, folder, config, base, head] = process.argv.slice(2);
const load = file => import(pathToFileURL(join(dist, 'run', file + '.js')).href);
const { readSignedRecord, readSettledOutcomes, readRegularFile, assertRealDirectory } = await load('record');
const { loadRecordKey, recordKeyPath, planMac, seatMac, macMatches } = await load('record-key');
for (const dir of [join(repo,'.review-panel'), join(repo,'.review-panel','runs'), folder]) assertRealDirectory(dir);
const key = loadRecordKey(recordKeyPath(config),{repoDir:repo,create:false});
const id = basename(folder);
const bytes = readRegularFile(join(folder,'plan.json'));
const mac = planMac(key,id,bytes);
assert(macMatches(mac,readRegularFile(join(folder,'plan.mac'))));
const plan = JSON.parse(bytes);
assert.equal(plan.kind,'review');
assert.equal(plan.version,1);
assert.equal(plan.scopingNote ?? '', readFileSync(0,'utf8'));
assert.equal(plan.runId,id);
assert.equal(plan.baseOid,base);
assert.equal(plan.headOid,head);
const roster = JSON.parse(readFileSync(config,'utf8')).roster;
assert.equal(plan.seats.length,roster.length);
for (const [i,s] of plan.seats.entries()) {
  assert.deepEqual([s.rosterId,s.provider,s.model,s.lens],[roster[i].id,roster[i].provider,roster[i].model,'holistic']);
}
const complete = existsSync(join(folder,'COMPLETE'));
let outcomes, interrupted = !complete;
if (complete) {
  const signed = readSignedRecord(folder,'review',key,'Gloves Off','Refuse altered evidence');
  const meta=JSON.parse(signed.get('meta.json'));
  assert.equal(meta.runId,id);
  assert.equal(meta.baseOid,base);
  assert.equal(meta.headOid,head);
  const execution = JSON.parse(signed.get('execution.json'));
  interrupted = execution.cancelled !== false || execution.lostCoverage.length !== 0;
  outcomes = execution.outcomes;
} else {
  // Pi's resume helper validates the settlement but intentionally omits the
  // replay and seat metadata. Bind the original bytes before using those fields.
  outcomes=readSettledOutcomes(folder,plan.seats,{runId:id,planMac:mac,key}).map((checked,i)=>{
    if (!checked) return undefined;
    const body=readRegularFile(join(folder,'seats',i+'.json'));
    const signature=readRegularFile(join(folder,'seats',i+'.mac'));
    if (!body || !macMatches(seatMac(key,id,mac,i,body),signature)) return undefined;
    const original=JSON.parse(body);
    assert.equal(original.index,i);
    return {...checked,seat:original.facts.seat,replay:original.facts.replay};
  });
}
assert.equal(outcomes.length,roster.length);
const seats=outcomes.map((row,i)=>{
  const s=plan.seats[i];
  if(!row) return {model:s.model,status:'missing',reason:'no authenticated response',findings:[]};
  for(const k of ['model','provider','rosterId','lens']) assert.equal(row.seat[k],s[k]);
  const {outcome, lifecycle, replay}=row;
  if(replay?.baseRef) assert.equal(replay.baseRef,base);
  const status=outcome.kind;
  if (status === 'voted') assert(Array.isArray(outcome.findings));
  if (outcome.findings !== undefined) assert(Array.isArray(outcome.findings));
  return {model:s.model,status,failureClass:outcome.class,aborted:interrupted || lifecycle?.aborted !== false,reason:status==='voted'?null:(outcome.reason||outcome.failure||status),
          tokens:lifecycle?.tokens, attempts:lifecycle?.attempts,seconds:(lifecycle?.durationMs||0)/1000,
          contextBytes:Buffer.byteLength(replay?.dataAppendix||''),findings:outcome.findings||[]};
});
process.stdout.write(JSON.stringify({id,complete,seats}));
