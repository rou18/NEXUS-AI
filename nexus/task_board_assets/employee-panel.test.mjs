import test from 'node:test';import assert from 'node:assert/strict';
import {employeeRecords,recordStatus} from './employee-panel.mjs';
test('employee history uses exact owners and never invents team-level personal work',()=>{
 const person={id:'T2-1'},office={available:true,live:{agents:[{id:'T2-1',current:{task:'a',status:'RUNNING'},last_activity:{task:'a',kind:'done'}}],handoffs:[{task_id:'a',from_team:'T2',to_team:'T4'},{task_id:'b',from_agent:'T2-1',to_agent:'T4-1'}],approvals:{rows:[{owner:'T2-2',status:'승인 대기'},{owner:'T2-1',status:'승인 대기'}]},errors:[{task:'other',reason:'bad'}]}};
 const before=JSON.stringify(office),rows=employeeRecords(person,office);assert.equal(rows.length,4);assert.equal(rows.filter(r=>r.kind==='개인 인계').length,1);
 assert.equal(recordStatus(rows[0]),'진행');assert.equal(recordStatus(rows[1]),'완료');assert.equal(recordStatus(rows[2]),'승인 대기');
 assert.deepEqual(employeeRecords(person,{...office,available:false}),[]);assert.equal(JSON.stringify(office),before);
});
