const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const context = vm.createContext({document:{addEventListener(){}}, structuredClone});
vm.runInContext(fs.readFileSync(path.join(__dirname,"condition-rule.js"),"utf8"),context);

function parse(desc) {
  context.desc=desc;
  return JSON.parse(vm.runInContext(`
    Object.assign(crModal,{type:"experience",text:"TO B销售/大客户销售/销售助理经验",
      draft:{desc,dims:[],en:true,kind:"experience_presence"},parsePending:true,protect:false});
    crParseNow();
    JSON.stringify(crNormalize({test:crModal.draft}).test)
  `,context));
}

test("快消和大客户/TOB销售任选，反例不回填为必选行业",()=>{
  const result=parse("有快消品行业经验或者大客户/TOB销售经验\n行业差距过大的不予考虑，比如黄牛倒票、酒水推销、地推、房地产销售、保险行业、线下门店店员");
  assert.deepEqual(result.dims,[{name:"经历类型",req:"required",concepts:["快消品","大客户销售","TOB销售"],aliases:[]}]);
  assert.deepEqual(result.ex,["黄牛倒票","酒水推销","地推","房地产销售","保险行业","线下门店店员"]);
});

test("单独排除房地产销售不应变成正向行业",()=>{
  const result=parse("有快消品行业经验，房地产销售不考虑");
  assert.deepEqual(result.ex,["房地产销售"]);
  assert.deepEqual(result.dims.find(d=>d.name==="行业").concepts,["快消品"]);
});

test("不列举具体行业也保留任选逻辑，不产生空排除项",()=>{
  const result=parse("有快消品行业经验或者大客户/TOB销售经验，行业差距过大的不予考虑。");
  assert.equal(result.mode,"standard");
  assert.deepEqual(result.dims.map(dim=>dim.concepts),[["快消品","大客户销售","TOB销售"]]);
  assert.deepEqual(result.ex,[]);
});
