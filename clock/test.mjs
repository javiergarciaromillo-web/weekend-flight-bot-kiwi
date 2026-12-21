import assert from 'node:assert/strict';
import {slot,dispatch} from './worker.mjs';
for (const [d,hours] of [['2027-01-01',[12,14]],['2027-03-28',[11,13]],['2027-07-07',[11,13]],['2027-10-31',[12,14]]]) {
  const active = [11,12,13,14].filter(h=>slot(Date.parse(d+'T'+h+':00:00Z')));
  assert.deepEqual(active,hours);
}
await assert.rejects(dispatch('',()=>assert.fail()));
await assert.rejects(dispatch('fixture',async()=>({ok:false,status:403})),/403/);
await dispatch('fixture',async(url,params)=>{
  assert.ok(url.endsWith('/daily_report.yml/dispatches'));
  assert.deepEqual(JSON.parse(params.body),{ref:'main',inputs:{force:false}});
  assert.equal(params.redirect,'error');
  return {ok:true};
});
