'use strict';
const assert=require('node:assert/strict'),{buildTimeline}=require('./timeline.cjs');const f=(n,t)=>({file:String(n).padStart(6,'0')+'.png',epoch_s:t,actor:'Alice'});
const normal=buildTimeline([f(0,10),f(1,10.5)],10,11);assert.deepEqual(normal.selected.map(x=>x.duration_s),[.5,.5]);assert.equal(normal.excluded.length,0);
const late=buildTimeline([f(0,10),f(1,10.5),f(2,11.02)],10,11);assert.deepEqual(late.selected.map(x=>x.duration_s),[.5,.5]);assert.equal(late.excluded[0].file,'000002.png');assert.equal(late.excluded[0].reason,'at or after recording end');
const edges=buildTimeline([f(0,9.99),f(1,10),f(2,10),f(3,11)],10,11);assert.equal(edges.selected.length,1);assert.equal(edges.selected[0].duration_s,1);assert.equal(edges.excluded.length,3);
assert.throws(()=>buildTimeline([f(0,11.02)],10,11),/No original frames/);console.log('PASS: normal interval, late frame, exact boundaries/duplicate, no in-range frame');
