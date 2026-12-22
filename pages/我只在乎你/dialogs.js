"use strict";
let activePageDialogs=0;
function pageDialog(message, initial, inputMode, choices=null) {
  if(activePageDialogs)return Promise.resolve(inputMode?null:false);
  activePageDialogs++;
  return new Promise(resolve=>{
    const overlay=document.createElement("div");
    overlay.className="dialog-overlay";
    const box=document.createElement("section");box.className="panel dialog-box";
    box.setAttribute("role","dialog");box.setAttribute("aria-modal","true");box.setAttribute("aria-label",message);
    const text=document.createElement("p");text.textContent=message;box.append(text);
    const input=document.createElement("input");
    if(inputMode){input.value=initial||"";box.append(input);}
    const actions=document.createElement("div");actions.className="actions";
    actions.style.marginTop="14px";
    const cancel=document.createElement("button");cancel.type="button";cancel.textContent="取消";
    const ok=document.createElement("button");ok.type="button";ok.className="btn-primary";ok.textContent="确认";
    const previous=document.activeElement;
    let settled=false;
    function finish(value){if(settled)return;settled=true;overlay.remove();activePageDialogs--;if(previous?.isConnected)previous.focus();resolve(value);}
    cancel.onclick=()=>finish(inputMode?null:false);
    ok.onclick=()=>finish(inputMode?input.value:true);
    actions.append(cancel);
    const targets=inputMode?[input,cancel]:[cancel];
    if(choices){cancel.onclick=()=>finish(null);for(const choice of choices){const b=document.createElement("button");b.type="button";b.textContent=choice.label;b.onclick=()=>finish(choice.value);actions.append(b);targets.push(b);}}
    else{actions.append(ok);targets.push(ok);}
    overlay.onkeydown=event=>{if(event.key==="Escape"){event.preventDefault();cancel.click();}if(event.key==="Enter"&&inputMode){event.preventDefault();ok.click();}if(event.key==="Tab"){const index=targets.indexOf(document.activeElement);event.preventDefault();targets[(index+(event.shiftKey?-1:1)+targets.length)%targets.length].focus();}};
    box.append(actions);overlay.append(box);document.body.append(overlay);(inputMode?input:cancel).focus();
  });
}
const pageConfirm=message=>pageDialog(message,"",false);
const pagePrompt=(message,initial="")=>pageDialog(message,initial,true);
const pageChoose=(message,choices)=>pageDialog(message,"",false,choices);
function pageChooseMany(message,items,limit=10) {
  if(activePageDialogs)return Promise.resolve(null);
  if(!Array.isArray(items)||!items.length)return Promise.resolve([]);
  const maximum=Math.max(1,Math.min(10,Number(limit)||10));
  activePageDialogs++;
  return new Promise(resolve=>{
    const overlay=document.createElement("div");overlay.className="dialog-overlay";
    const box=document.createElement("section");box.className="panel dialog-box companion-import-dialog";
    box.setAttribute("role","dialog");box.setAttribute("aria-modal","true");box.setAttribute("aria-label",message);
    const heading=document.createElement("p");heading.textContent=message;box.append(heading);
    const counter=document.createElement("p");counter.className="hint companion-import-count";box.append(counter);
    const search=document.createElement("input");search.type="search";search.placeholder="搜索作品标题";search.setAttribute("aria-label","搜索陪伴作品");box.append(search);
    const list=document.createElement("div");list.className="companion-import-list";
    list.style.maxHeight="min(55vh, 520px)";list.style.overflowY="auto";
    const selected=new Set();
    const controls=[];
    const noMatch=document.createElement("p");noMatch.className="hint";noMatch.textContent="没有匹配的作品。";noMatch.hidden=true;
    const submit=document.createElement("button");submit.type="button";submit.className="btn-primary";
    submit.textContent="导入所选";submit.disabled=true;
    const cancel=document.createElement("button");cancel.type="button";cancel.textContent="取消";
    const previous=document.activeElement;
    let settled=false;
    function update(){
      counter.textContent=`已选 ${selected.size} 份，最多 ${maximum} 份`;
      submit.disabled=selected.size<1||selected.size>maximum;
      const needle=search.value.trim().toLocaleLowerCase();
      let visible=0;
      for(const control of controls){
        control.setAttribute("aria-checked",String(selected.has(control.dataset.value)));
        control.hidden=Boolean(needle&&!control.dataset.search.includes(needle));
        if(!control.hidden)visible++;
      }
      noMatch.hidden=!controls.length||visible>0;
    }
    function finish(value){if(settled)return;settled=true;overlay.remove();activePageDialogs--;if(previous?.isConnected)previous.focus();resolve(value);}
    for(const item of items){
      if(!item||typeof item.id!=="string"||!item.id)continue;
      const control=document.createElement("button");control.type="button";control.className="companion-import-choice";
      control.dataset.value=item.id;control.setAttribute("role","checkbox");control.setAttribute("aria-checked","false");
      control.dataset.search=(String(item.title||"")+" "+String(item.work_type||"")).toLocaleLowerCase();
      const title=document.createElement("strong");title.textContent=String(item.title||"未命名作品");control.append(title);
      const detail=document.createElement("span");detail.className="hint";
      detail.textContent=(item.work_type?String(item.work_type)+" · ":"")+(item.status==="drafting"?"草稿":"完稿")+(item.revision?` · 第 ${item.revision} 版`:"");
      control.append(detail);
      control.onclick=()=>{
        if(selected.has(item.id))selected.delete(item.id);
        else if(selected.size<maximum)selected.add(item.id);
        update();
      };
      controls.push(control);list.append(control);
    }
    if(!controls.length){const empty=document.createElement("p");empty.className="hint";empty.textContent="没有可导入的文本作品。";list.append(empty);}
    list.append(noMatch);search.oninput=update;
    cancel.onclick=()=>finish(null);submit.onclick=()=>finish([...selected]);
    const actions=document.createElement("div");actions.className="actions";actions.style.marginTop="14px";
    actions.append(cancel,submit);box.append(list,actions);overlay.append(box);document.body.append(overlay);update();
    overlay.onkeydown=event=>{
      if(event.key==="Escape"){event.preventDefault();cancel.click();}
      if(event.key==="Enter"&&document.activeElement?.className==="companion-import-choice"){
        event.preventDefault();document.activeElement.click();
      }
      if(event.key==="Tab"){
        event.preventDefault();
        const targets=[search,...controls.filter(control=>!control.hidden),cancel,...(submit.disabled?[]:[submit])];
        const index=targets.indexOf(document.activeElement);
        targets[(index+(event.shiftKey?-1:1)+targets.length)%targets.length]?.focus();
      }
    };
    search.focus();
  });
}
function pageForm(message,fields,submitLabel="保存") {
  if(activePageDialogs)return Promise.resolve(null);
  activePageDialogs++;
  return new Promise(resolve=>{
    const overlay=document.createElement("div");overlay.className="dialog-overlay";
    const box=document.createElement("section");box.className="panel dialog-box";
    box.setAttribute("role","dialog");box.setAttribute("aria-modal","true");box.setAttribute("aria-label",message);
    const text=document.createElement("p");text.textContent=message;box.append(text);
    const inputs=fields.map(field=>{
      const label=document.createElement("label");label.className="field";
      const caption=document.createElement("span");caption.textContent=field.label||"";
      let input;
      if(Array.isArray(field.options)&&field.options.length){
        input=document.createElement("select");
        const values=field.options.map(option=>String(option.value??option.label??""));
        field.options.forEach((option,index)=>{
          const item=document.createElement("option");
          item.value=values[index];
          item.textContent=option.label??values[index];
          if(values[index]===String(field.value??""))item.selected=true;
          input.append(item);
        });
        // 显式回填，保证 value 一定是选项里的一个
        input.value=values.includes(String(field.value??""))?String(field.value):values[0];
      }else{
        input=document.createElement("input");
        input.value=field.value||"";
        input.maxLength=field.maxLength||600;
        if(field.placeholder)input.placeholder=field.placeholder;
      }
      label.append(caption);label.append(input);box.append(label);return input;
    });
    const actions=document.createElement("div");actions.className="actions";actions.style.marginTop="14px";
    const cancel=document.createElement("button");cancel.type="button";cancel.textContent="取消";
    const ok=document.createElement("button");ok.type="button";ok.className="btn-primary";ok.textContent=submitLabel;
    const previous=document.activeElement;
    let settled=false;
    function finish(value){if(settled)return;settled=true;overlay.remove();activePageDialogs--;if(previous?.isConnected)previous.focus();resolve(value);}
    cancel.onclick=()=>finish(null);
    ok.onclick=()=>finish(inputs.map(input=>input.value));
    actions.append(cancel);actions.append(ok);
    overlay.onkeydown=event=>{
      if(event.key==="Escape"){event.preventDefault();cancel.click();}
      if(event.key==="Enter"){event.preventDefault();ok.click();}
      if(event.key==="Tab"){const targets=[...inputs,cancel,ok];const index=targets.indexOf(document.activeElement);event.preventDefault();targets[(index+(event.shiftKey?-1:1)+targets.length)%targets.length].focus();}
    };
    box.append(actions);overlay.append(box);document.body.append(overlay);(inputs[0]||cancel).focus();
  });
}
