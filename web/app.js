'use strict';
const $ = s => document.querySelector(s);
let selected=null, current=null, service=null, modelSettings=null, template=null, polling=null;
let pendingSubsections=null;
let refreshDisconnected = false;
let factsDirty=false, editorDirty=false, report=null, loadedVersion=null, currentChapter=0, uploadBusy=false, view='materials';
let materialsPlan=null, chapterPrompts={};
let preflightApproved=false, preflightBusy=false;
const dirtyFileForms=new Set(), dirtyAssetForms=new Set();

const selectedFileIds = new Set();
let deletingFiles = false;
const fileBatch = el('div', undefined, 'file-batch hidden');
const fileSelection = el('span', '', 'muted');
fileSelection.setAttribute('aria-live', 'polite');
const deleteSelectedFiles = button('删除所选', async () => {
  if (!current || current.busy || uploadBusy || deletingFiles || !selectedFileIds.size) return;
  if (factsDirty || editorDirty || dirtyFileForms.size || dirtyAssetForms.size) {
    throw new Error('请先保存未提交的项目信息、草稿或资料设置，再删除文件');
  }
  const files = current.files.filter(file => selectedFileIds.has(file.id));
  if (!files.length) return;
  const list = files.slice(0, 6).map(file => '• ' + file.name).join('\n');
  const more = files.length > 6 ? '\n…' : '';
  if (!confirm('删除选中的 ' + files.length + ' 份项目资料？\n\n' + list + more +
    '\n\n文件将移出项目列表，本地保留恢复副本。历史报告仍可查看。')) return;
  deletingFiles = true;
  updateFileBatch(current);
  try {
    const result = await post(endpoint('delete-files'), {ids: files.map(file => file.id)});
    selectedFileIds.clear();
    await refresh();
    notify(result.message);
  } finally {
    deletingFiles = false;
    if (current) updateFileBatch(current);
  }
}, 'secondary delete-selected-files');
deleteSelectedFiles.disabled = true;
fileBatch.append(fileSelection, deleteSelectedFiles);
$('#files').before(fileBatch);

function fileSelectionBox(file) {
  const box = el('input', undefined, 'file-selection-box');
  box.type = 'checkbox';
  box.dataset.fileId=file.id;
  box.setAttribute('aria-label', '选择文件：' + file.name);
  box.checked = selectedFileIds.has(file.id);
  box.onchange = () => {
    if (box.checked) selectedFileIds.add(file.id);
    else selectedFileIds.delete(file.id);
    updateFileBatch(current);
  };
  return box;
}

function updateFileBatch(project) {
  const currentIds = new Set(project.files.map(file => file.id));
  for (const id of selectedFileIds) if (!currentIds.has(id)) selectedFileIds.delete(id);
  const blocked = project.busy || uploadBusy || deletingFiles;
  fileBatch.classList.toggle('hidden', !currentIds.size);
  fileSelection.textContent = selectedFileIds.size ? '已选择 ' + selectedFileIds.size + ' 份文件' : '';
  deleteSelectedFiles.disabled = blocked || !selectedFileIds.size;
  deleteSelectedFiles.textContent = deletingFiles ? '删除中…' : '删除所选';
  for (const box of $('#files').querySelectorAll('.file-selection-box')) box.disabled = blocked;
}
let toastTimer;
function notify(text){$('#toast').textContent=text;$('#toast').classList.remove('hidden');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.add('hidden'),7000);}
function el(tag,text,className){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(className)node.className=className;return node;}
async function api(path,options={}){const response=await fetch(path,options);let data;try{data=await response.json();}catch{throw new Error('服务返回异常，请刷新页面或重新启动工作台');}if(response.status===401){$('#login').classList.remove('hidden');throw new Error(data.error||'请登录');}if(!response.ok)throw new Error(data.error||'请求失败');return data;}
const post=(path,data={})=>{const action=path.split('/').pop();if(selected&&path.startsWith('/api/projects/'+selected+'/')&&['insert-source-image','remove-source-image','generate','edit','reuse-source-table','outline-edit','save-working','subsection-approval','chapter-approval','chapter-order','assembly-check','assemble'].includes(action)){data={...data,working_revision:current?.working_revision||0};if(['insert-source-image','remove-source-image','generate','edit','reuse-source-table','outline-edit'].includes(action))data.defer_version=true;}return api(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});};
const endpoint=action=>`/api/projects/${selected}/${action}`;
const selectedModel=()=>$('#model-select').value;
function button(text,fn,style='secondary'){const b=el('button',text,style);b.type='button';b.onclick=async()=>{try{await fn();}catch(error){notify(error.message);}};return b;}
function download(name,label,version){const a=el('a',label||name);a.href=endpoint('download/'+name)+(version?'?version='+encodeURIComponent(version):'');a.download=name;if(name==='report.docx'&&!version)a.onclick=async event=>{if(editorDirty){event.preventDefault();try{await saveSection();const fresh=el('a');fresh.href=endpoint('download/report.docx');fresh.download='report.docx';document.body.append(fresh);fresh.click();fresh.remove();}catch(error){notify(error.message);}}};return a;}
function showView(name){view=name;document.querySelectorAll('[data-view]').forEach(b=>{const active=b.dataset.view===name;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));});document.querySelectorAll('.view-panel').forEach(p=>p.classList.toggle('hidden',p.id!=='view-'+name));}
for(const b of document.querySelectorAll('[data-view]'))b.onclick=()=>{showView(b.dataset.view);if(b.dataset.view==='knowledge')loadKnowledge().catch(error=>notify(error.message));};
for(const b of document.querySelectorAll('[data-close]'))b.onclick=()=>$('#'+b.dataset.close).close();
$('#to-draft').onclick=()=>{showView('draft');window.scrollTo({top:0,behavior:'smooth'});};
function projectDialog(){$('#project-name').value='';$('#project-dialog').showModal();$('#project-name').focus();}
$('#new-project').onclick=projectDialog;$('#welcome-new').onclick=projectDialog;
$('#project-form').onsubmit=async e=>{e.preventDefault();try{const project=await post('/api/projects',{name:$('#project-name').value,report_type:$('#project-report-type').value});$('#project-dialog').close();await selectProject(project.id);}catch(error){notify(error.message);}};
$('#login-form').onsubmit=async e=>{e.preventDefault();try{await post('/api/login',{password:$('#password').value});$('#password').value='';$('#login').classList.add('hidden');await init();}catch(error){$('#login-error').textContent=error.message;}};
async function listProjects(){const projects=await api('/api/projects');$('#projects').replaceChildren();for(const p of projects){const b=button(p.name,()=>selectProject(p.id),p.id===selected?'active':'');b.title=p.name;$('#projects').append(b);}return projects;}
async function selectProject(id){if(id===selected)return;if(deletingFiles)throw new Error('正在删除文件，请稍候');if(preflightBusy)throw new Error('资料检查正在进行，请先停止或等待完成');if(current){if((dirtyFileForms.size||dirtyAssetForms.size)&&!confirm('资料或图件设置尚未保存，切换项目将丢失这些修改。是否继续？'))return;if(factsDirty)await saveFacts();if(editorDirty)await saveSection();}materialsPlan=null;chapterPrompts={};pendingSubsections=null;preflightApproved=false;dirtyFileForms.clear();dirtyAssetForms.clear();selectedFileIds.clear();$('#preflight-content').replaceChildren();const advisor=$('#materials-advisor');if(advisor){advisor.replaceChildren();advisor.classList.add('hidden');}selected=id;current=null;report=null;loadedVersion=null;factsDirty=false;editorDirty=false;currentChapter=0;clearTimeout(polling);localStorage.setItem('safety-selected',id);$('#workspace').classList.remove('hidden');$('#welcome').classList.add('hidden');$('#flow-steps').value='';$('#map-address').value='';$('#instructions').value='';$('#upload-results').replaceChildren();$('#map-candidates').replaceChildren();showView('materials');await listProjects();await refresh();}
async function refresh() {
  if (!selected) return;
  clearTimeout(polling);
  const projectId = selected;
  try {
    const wasBusy = current?.busy;
    const project = await api(`/api/projects/${projectId}`);
    if (selected !== projectId) return;
    current = project;
    refreshDisconnected = false;
    if(template?.report_type!==(current.report_type||'facility_design')||template.project_id!==selected||template.template_key!==((current.report_template?.sha256||'')+':'+(current.outline_revision||0))){
      template=await api('/api/template?project_id='+encodeURIComponent(selected));template.project_id=selected;template.template_key=(current.report_template?.sha256||'')+':'+(current.outline_revision||0);
      buildChapterChecks();
    }
    render(current);
    if (wasBusy && !current.busy && !current.error) notify(current.message);
    if (current.has_report && !editorDirty && (loadedVersion !== current.report_version || report?._workflow_revision!==current.data_revision || report?._working_revision!==(current.working_revision||0))) await loadReport();
    if (current.busy) polling = setTimeout(refresh, 1500);
  } catch (error) {
    if (selected !== projectId) return;
    if (error instanceof TypeError) {
      if (!refreshDisconnected) notify('暂时无法连接工作台，正在自动重连。已上传资料和已保存草稿仍保存在本机。');
      refreshDisconnected = true;
      polling = setTimeout(refresh, 5000);
    } else {
      notify(error.message);
    }
  }
}
function prepareChapterScope(project){const scope=$('#generation-scope');scope.querySelector('[value=selected]').disabled=false;if(scope.dataset.projectId===project.id)return;scope.dataset.projectId=project.id;scope.value='selected';const boxes=[...$('#chapter-checks').querySelectorAll('input[type=checkbox]')];boxes.forEach((box,index)=>box.checked=!project.has_report&&index===0);$('#chapter-checks').classList.toggle('hidden',false);}
function renderWorkflowSummary(project){
 const active=project.files.filter(file=>file.active!==false).length;
 const pending=project.fields.filter(field=>field.value&&!field.confirmed).length;
 const entries=[
  ['01','整理资料',active?`${active} 份资料${project.analysis_dirty?' · 待读取':' · 已导入'}`:'上传项目资料','materials',null],
  ['02','核对信息',!project.fields.length?'读取资料后核对':pending?`${pending} 项等待确认`:'已填写信息已确认','materials','#facts-card'],
  ['03','逐章编写',project.has_report?'继续编辑或按章修订':'选择模型并生成草稿','draft',null]
 ];
 const root=$('#workflow-summary');root.replaceChildren();
 for(const [index,title,detail,target,anchor] of entries){const control=button('',()=>{showView(target);if(anchor)$(anchor).scrollIntoView({behavior:'smooth',block:'start'});else window.scrollTo({top:0,behavior:'smooth'});},'workflow-step');const text=el('span');text.append(el('strong',title),el('small',detail));control.append(el('span',index,'step-index'),text);root.append(control);}
}
function renderIntakeUpdate(project) {
  const info = $('#intake-update');
  if (!info) return;
  const stats = project.intake_update;
  if (project.busy && project.current_operation === 'analyze') {
    info.textContent = project.message;
    return;
  }
  if (!stats) {
    info.textContent = '仅解析新增或变化的资料。首次启用模型或切换模型时，会从已有资料中筛选相关片段。';
    return;
  }
  const v = stats.vectors;
  const vectors = v ? `向量写入 ${v.written}、移除 ${v.removed}、复用 ${v.reused} 条` :
    project.chunk_count ? '向量索引未就绪，请查看读取提示' : '暂无项目文字片段';
  const failed = stats.failed ? ` · 失败 ${stats.failed} 份` : '';
  const frames = stats.added_frames ? ` · 视频补查 ${stats.added_frames} 帧，新增 ${stats.added_frame_texts} 帧文字` : '';
  info.textContent = `上次更新 · 解析 ${stats.parsed} 份 · 复用 ${stats.reused} 份${frames}${failed} · 结构化提取 ${stats.structured} 份 · 模型筛选范围 ${stats.model_files} 份 · ${vectors}`;
}
function render(project){renderIntakeUpdate(project);renderTemplateSettings(project);renderWorkflowSummary(project);prepareChapterScope(project);const isFacility=(project.report_type||'facility_design')==='facility_design';$('#measures-card').classList.toggle('hidden',!isFacility);$('#calculations-card').classList.toggle('hidden',!isFacility);$('#report-type-notice').textContent='当前类型：'+(template?.report_name||'安全设施设计报告')+'。章节结构和专业规则须经双方结合对应样本确认；报告仅供专业人员审核。'+(isFacility?'':'可使用专业工作记录承接核查、评价或应急准备；专属规则和真实样本仍需验证。');$('#project-title').textContent=project.name;const fileCount=$('#file-count');if(fileCount)fileCount.textContent=project.files.filter(f=>f.active!==false).length+' 个有效文件';$('#upload-title').textContent=project.files.length?'继续补充项目资料':'导入项目资料';$('#progress').classList.toggle('hidden',!project.busy);$('#progress-text').textContent=project.message;const stop=$('#cancel-generation');stop.classList.toggle('hidden',!project.busy||!['analyze','generate','preflight','knowledge-qa','structured-extract'].includes(project.current_operation));stop.disabled=project.cancel_requested;stop.textContent=project.cancel_requested?'正在停止…':project.current_operation==='analyze'?'停止读取':project.current_operation==='preflight'?'停止资料检查':project.current_operation==='knowledge-qa'?'停止问答':project.current_operation==='structured-extract'?'停止提取':'停止生成';const notice=$('#project-notice');const notices=[];if(project.analysis_dirty)notices.push('有新增或变更资料，请读取更新；已有信息和草稿保留。');if(project.report_outdated&&project.has_report)notices.push('当前草稿生成后，资料或信息已有更新，可选择相关章节修订。');if(project.error&&!project.busy)notices.push('上次任务未完成：'+project.error+'。已有报告版本保留。模型连接测试结果只代表测试时选择的配置。');notice.textContent=notices.join(' ');notice.classList.toggle('hidden',!notices.length);notice.classList.toggle('error',Boolean(project.error&&!project.busy));notice.style.cssText=project.error&&!project.busy?'background:#fff0ee;border-color:#e6c1bd;color:#963f37':'';if(project.error&&!project.busy&&project.error!==render.lastError)notify(project.error);render.lastError=project.error;
 for(const id of ['analyze','generate','make-flow','find-location','choose-files','choose-folder','add-figure','save-section','confirm-filled','save-facts'])$('#'+id).disabled=project.busy||uploadBusy;$('#save-section').disabled=project.busy||!project.has_report;$('#analyze').disabled=project.busy||uploadBusy||(!project.files.some(f=>f.active!==false)&&!project.analysis_dirty);$('#generate').disabled=project.busy||!project.chunk_count;
 if(!factsDirty)renderFacts(project.fields);if(!dirtyFileForms.size)renderFiles(project.files);if(!dirtyAssetForms.size)renderAssets(project.files);updateFileBatch(project);renderHistory(project.versions||[]);$('#version-count').textContent=project.versions?.length||'';$('#chunk-count').textContent=(project.chunk_count||0)+' 个证据块';$('#warnings').replaceChildren();for(const w of project.warnings||[])$('#warnings').append(el('p',w));$('#evidence').replaceChildren();for(const item of project.evidence||[]){const div=el('div',undefined,'evidence-item');div.append(el('strong',item.source+' · '+item.locator),el('p',item.text));$('#evidence').append(div);}$('#figures').replaceChildren();for(const name of project.downloads||[])if(['flow.svg','flow.png','map.png','map.json'].includes(name))$('#figures').append(download(name,{'flow.svg':'流程图 SVG','flow.png':'流程图 PNG','map.png':'位置地图','map.json':'地图来源记录'}[name]));
}
function renderFiles(files){$('#files').replaceChildren();for(const f of files){const row=el('div',undefined,'file-row'+(f.active===false?' excluded':''));const name=el('div');name.append(el('strong',f.name),el('small',(f.size/1e6).toFixed(2)+' MB · '+(f.read_status||f.status||'待读取')));window.ansheProjectActions?.(name,f,current);const select=el('select');select.setAttribute('aria-label',f.name+'的用途');for(const [value,label] of [['source','本项目事实资料'],['reference','参考报告 / 文风'],['figure','图件'],['attachment','仅归档']]){const o=el('option',label);o.value=value;o.selected=f.role===value;select.append(o);}select.disabled=current.busy;select.onchange=async()=>{try{await post(endpoint('files'),{id:f.id,role:select.value});await refresh();}catch(error){notify(error.message);select.value=f.role;}};const metadata=el('details',undefined,'file-metadata');metadata.addEventListener('input',()=>dirtyFileForms.add(f.id));metadata.addEventListener('change',()=>dirtyFileForms.add(f.id));metadata.append(el('summary','资料类型、来源、日期与版本'));const source=el('input');source.value=f.document_source||'';source.maxLength=300;source.placeholder='来源单位或提供人';source.setAttribute('aria-label',f.name+'资料来源');const type=el('select');type.setAttribute('aria-label',f.name+'资料类型');for(const [value,label] of [['project_filing','备案/审批'],['company_certificate','企业证明'],['process','工艺设备'],['materials','原辅材料/SDS'],['drawing','专业图纸'],['safety_analysis','安全条件综合分析报告'],['historical_design','历史设计报告'],['expert_review','专家评审资料'],['other','其他']]){const o=el('option',label);o.value=value;o.selected=(f.document_type||'other')===value;type.append(o);}const docDate=el('input');docDate.type='date';docDate.value=f.document_date||'';docDate.setAttribute('aria-label',f.name+'资料日期');const version=el('input');version.maxLength=120;version.value=f.document_version||'';version.placeholder='文件版次/修订号';version.setAttribute('aria-label',f.name+'资料版本');const saveMeta=button('保存资料元数据',async()=>{await post(endpoint('files'),{id:f.id,document_type:type.value,document_source:source.value,document_date:docDate.value,document_version:version.value});dirtyFileForms.delete(f.id);await refresh();notify('资料元数据已保存，必要时请重新读取资料');});saveMeta.disabled=current.busy;metadata.append(type,source,docDate,version,saveMeta);const toggle=button(f.active===false?'重新纳入':'暂不使用',async()=>{await post(endpoint('files'),{id:f.id,active:f.active===false});await refresh();});toggle.disabled=current.busy;const remove=button('删除',async()=>{if(!confirm('删除项目中的“'+f.name+'”？\n将删除上传副本并清除当前解析和检索缓存，需要重新读取剩余资料。原电脑文件不受影响；已有报告版本及引用快照保留。'))return;remove.disabled=true;try{await post(endpoint('delete-files'),{ids:[f.id]});dirtyFileForms.delete(f.id);dirtyAssetForms.delete(f.id);materialsPlan=null;row.remove();await refresh();notify('已删除，请重新读取剩余资料');}catch(error){remove.disabled=!!current.busy;throw error;}},'danger');remove.disabled=current.busy;remove.setAttribute('aria-label','删除文件 '+f.name);const actions=el('div',undefined,'file-actions');actions.append(toggle,remove);row.append(fileSelectionBox(f),name,select,metadata,actions);$('#files').append(row);}}
function renderFacts(fields){$('#facts').replaceChildren();if(!fields.length){$('#facts').className='empty-small';$('#facts').textContent='读取资料后会显示提取候选；已有项目的手工填写内容将保留。';return;}$('#facts').className='';for(const field of fields){const row=el('div',undefined,'fact');row.dataset.key=field.key;const label=el('label',field.label);label.htmlFor='fact-'+field.key;const content=el('div');const input=el('input');input.type='text';input.id='fact-'+field.key;input.value=field.value;input.maxLength=2000;input.placeholder='未提取，请核对原资料后填写';input.disabled=current.busy;const check=el('input');check.type='checkbox';check.checked=field.confirmed;check.disabled=current.busy;check.onchange=()=>factsDirty=true;input.oninput=()=>{factsDirty=true;check.checked=false;};content.append(input);if(field.conflict){const select=el('select');select.setAttribute('aria-label',field.label+'候选值');select.append(el('option','存在多个候选，请对照资料选择'));for(const candidate of [...new Map(field.candidates.map(c=>[c.value,c])).values()]){const o=el('option',candidate.value);o.value=candidate.value;select.append(o);}select.disabled=current.busy;select.onchange=()=>{if(select.selectedIndex){input.value=select.value;check.checked=false;factsDirty=true;}};content.append(select);}const sources=field.candidates?.slice(0,2).map(c=>c.source+' '+c.locator).join('；');content.append(el('small',field.changed?'新增资料出现不同信息，请重新核对。':sources||'人工填写内容将保留，并标记为人工核对。',field.changed||field.conflict?'conflict':''));const confirmation=el('label',undefined,'confirmation');confirmation.append(check,document.createTextNode('已核对'));row.append(label,content,confirmation);$('#facts').append(row);}}
function readFacts(){return [...document.querySelectorAll('.fact')].map(row=>({key:row.dataset.key,value:row.querySelector('input[type=text]').value,confirmed:row.querySelector('input[type=checkbox]').checked}));}
async function saveFacts(){if(!current?.fields.length)return;await post(endpoint('facts'),{fields:readFacts()});factsDirty=false;}
$('#save-facts').onclick=async()=>{try{await saveFacts();notify('信息已保存');await refresh();}catch(error){notify(error.message);}};
function confirmFilled(){for(const row of document.querySelectorAll('.fact'))if(row.querySelector('input[type=text]').value.trim())row.querySelector('input[type=checkbox]').checked=true;factsDirty=true;}
$('#confirm-filled').onclick=async()=>{try{confirmFilled();await saveFacts();notify('已确认并保存填写内容');await refresh();}catch(error){notify(error.message);}};
$('#choose-files').onclick=()=>$('#file-input').click();$('#choose-folder').onclick=()=>$('#folder-input').click();$('#add-figure').onclick=()=>$('#figure-input').click();
$('#file-input').onchange=e=>upload([...e.target.files]);$('#folder-input').onchange=e=>upload([...e.target.files]);$('#figure-input').onchange=e=>upload([...e.target.files],'figure');
const zone=$('#dropzone');zone.onclick=()=>{if(!current.busy&&!uploadBusy)$('#file-input').click();};zone.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();zone.click();}};zone.ondragover=e=>{e.preventDefault();zone.classList.add('drag');};zone.ondragleave=()=>zone.classList.remove('drag');zone.ondrop=e=>{e.preventDefault();zone.classList.remove('drag');upload([...e.dataTransfer.files]);};
async function upload(files,role){if(!selected||current.busy||uploadBusy||!files.length)return;try{if(factsDirty)await saveFacts();if(editorDirty)await saveSection();uploadBusy=true;render(current);$('#upload-results').replaceChildren();let added=0;for(let i=0;i<files.length;i++){const file=files[i];const line=el('p',`${i+1}/${files.length} · ${file.name}：上传中`);$('#upload-results').append(line);try{const isVideo=/\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(file.name);if(file.size>(isVideo?512000000:80000000))throw new Error(isVideo?'视频超过 512 MB，请先分段':'普通文件超过 80 MB');const result=await api(endpoint('upload')+'?name='+encodeURIComponent(file.name)+'&role='+encodeURIComponent(role||$('#upload-role').value),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});line.textContent=file.name+'：'+result.message;if(!result.skipped&&!result.duplicate)added++;}catch(error){line.textContent=file.name+'：'+error.message;line.classList.add('error');}}notify(added?'新增 '+added+' 份资料，已有信息和草稿已保留。请读取更新。':'未新增文件，请查看逐项导入结果');}catch(error){notify(error.message);}finally{uploadBusy=false;for(const id of ['file-input','folder-input','figure-input'])$('#'+id).value='';await refresh();}}
$('#analyze').onclick=async()=>{try{if(factsDirty)await saveFacts();if($('#ai-extract').checked&&!selectedModel()){openModelSettings();return;}await post(endpoint('analyze'),{ai_extract:$('#ai-extract').checked,model_id:selectedModel()});await refresh();}catch(error){notify(error.message);}};
function renderAssets(files){$('#asset-list').replaceChildren();for(const f of files.filter(f=>f.active!==false&&(f.role==='figure'||f.renderable&&f.role==='attachment'||/\.(dwg|dxf|svg)$/i.test(f.name)))){const card=el('div',undefined,'asset-card');card.addEventListener('input',()=>dirtyAssetForms.add(f.id));card.addEventListener('change',()=>dirtyAssetForms.add(f.id));card.append(el('strong',f.name),el('small',f.status||''));const label=el('label','报告图题');const caption=el('input');caption.value=f.caption||f.name;caption.maxLength=160;label.append(caption);card.append(label);let pages=null;if(/\.pdf$/i.test(f.name)){const p=el('label','使用页码，例如 1,3-5');pages=el('input');pages.value=f.pages||'1';p.append(pages);card.append(p);}const placeLabel=el('label','插入位置');const place=el('select');place.setAttribute('aria-label',f.name+'插入位置');const appendOption=el('option','报告文末 · 项目图件');appendOption.value='';place.append(appendOption);const saved=f.figure_resolved_placement||f.figure_placement||{};const savedValue=saved.section_id?JSON.stringify({section_id:saved.section_id,paragraph_index:saved.paragraph_index??null}):'';for(const section of report?.sections||[]){const ident=sectionId(section);if(!ident)continue;const option=el('option',section.title+' · 章节末尾');option.value=JSON.stringify({section_id:ident,paragraph_index:null});place.append(option);(section.paragraphs||[]).forEach((paragraph,index)=>{const short=(paragraph.text||'').replace(/\s+/g,' ').slice(0,38);const opt=el('option',section.title+' · 第'+(index+1)+'段后：'+short);opt.value=JSON.stringify({section_id:ident,paragraph_index:index});place.append(opt);});}if(f.figure_placement_warning||(savedValue&&![...place.options].some(o=>o.value===savedValue))){const option=el('option','原位置已失效，请重新选择');option.value='__stale__';place.append(option);place.value='__stale__';}else place.value=savedValue;place.disabled=!f.renderable||current.busy;placeLabel.append(place);card.append(placeLabel);if(f.figure_placement_warning)card.append(el('small',f.figure_placement_warning,'conflict'));if(!report)card.append(el('small','生成草稿后可选择章节或段落；当前可先放在文末。'));const checkLabel=el('label',undefined,'checkbox-label');const check=el('input');check.type='checkbox';check.checked=!!f.include;check.disabled=!f.renderable||current.busy;checkLabel.append(check,document.createTextNode(f.renderable?'放入报告':'需先导出 PDF/图片'));card.append(checkLabel);const actions=el('div',undefined,'asset-actions');if(f.renderable)actions.append(button('预览',async()=>{let page=1;if(pages){const first=pages.value.match(/\d+/);page=first?Number(first[0]):1;}$('#image-preview').src=endpoint('files/'+f.id+'/preview')+'?page='+page;$('#image-dialog').showModal();}));actions.append(button('保存图件设置',async()=>{if(place.value==='__stale__')throw Error('原插入位置已失效，请重新选择');await post(endpoint('files'),{id:f.id,caption:caption.value,include:check.checked,figure_placement:place.value?JSON.parse(place.value):{},figure_placement_base_version:current.report_version||'',...(pages?{pages:pages.value}:{})});dirtyAssetForms.delete(f.id);notify('已保存，下一次生成或保存草稿时更新导出');await refresh();}));const original=el('a','下载原文件');original.href=endpoint('files/'+f.id+'/download');actions.append(original);card.append(actions);$('#asset-list').append(card);}}
$('#image-preview').onerror=()=>notify('图件无法预览，请检查页码、依赖和原文件格式');
$('#make-flow').onclick=async()=>{try{const result=await post(endpoint('flow'),{steps:$('#flow-steps').value.split('\n').map(s=>s.trim()).filter(Boolean)});notify(result.message);await refresh();}catch(error){notify(error.message);}};
$('#find-location').onclick=async()=>{try{const result=await post(endpoint('geocode'),{address:$('#map-address').value});$('#map-candidates').replaceChildren();if(!result.candidates.length)notify('没有匹配位置，请补充详细地址');for(const c of result.candidates)$('#map-candidates').append(button(c.address+' · '+c.level+' · 确认并取图',async()=>{const result=await post(endpoint('map'),c);notify(result.message);await refresh();}));}catch(error){notify(error.message);}};
function renderModels(preferred){const previous=preferred||$('#model-select').value||modelSettings.default_model_id;$('#model-select').replaceChildren();if(!modelSettings.models.length){const o=el('option','请点击“配置或添加模型”');o.value='';$('#model-select').append(o);}for(const model of modelSettings.models){const o=el('option',model.name+' · '+model.model);o.value=model.id;$('#model-select').append(o);}if(modelSettings.models.some(m=>m.id===previous))$('#model-select').value=previous;$('#header-model').textContent=modelSettings.models.length?'模型已配置 · 可切换':'配置编写模型';}
async function loadSettings(preferred){modelSettings=await api('/api/settings');renderModels(preferred);}
function openModelSettings(){if(!modelSettings){notify('模型设置正在加载，请稍后再试');return;}const select=$('#saved-model');select.replaceChildren();const fresh=el('option','＋ 添加新模型');fresh.value='';select.append(fresh);for(const m of modelSettings.models){const o=el('option',m.name+' · '+m.model);o.value=m.id;select.append(o);}$('#provider').replaceChildren();for(const p of modelSettings.presets){const o=el('option',p.name);o.value=p.id;$('#provider').append(o);}select.value=selectedModel()||'';fillModel(select.value);$('#model-dialog').showModal();}
for(const id of ['open-models','header-model','configure-model'])$('#'+id).onclick=openModelSettings;
function fillModel(id){const model=modelSettings.models.find(m=>m.id===id);$('#provider').value=model?.provider||'deepseek';$('#model-name').value=model?.name||'';$('#base-url').value=model?.base_url||modelSettings.presets.find(p=>p.id===$('#provider').value)?.base_url||'';$('#api-key').value='';$('#api-key').placeholder=model?.key_saved?'密钥已保存，留空保持；更换地址需重新输入':'填写供应商密钥；本机模型可留空';$('#model-id').value=model?.model||'';$('#json-mode').checked=model?.json_mode!==false;$('#available-models').replaceChildren();$('#model-result').textContent='';providerHint();}
$('#saved-model').onchange=()=>fillModel($('#saved-model').value);
function providerHint(){$('#provider-hint').textContent=$('#provider').value==='qwen'?'默认北京区域地址；也可填写公司工作空间地址。API Key 与地域、计费方式须匹配。':$('#provider').value==='ollama'?'需要电脑已运行 Ollama 并安装模型。模型 ID 可从服务获取。':'填写 API 基础地址，不要包含 /chat/completions；模型 ID 可从服务获取或手工填写。';}
$('#provider').onchange=()=>{const p=modelSettings.presets.find(p=>p.id===$('#provider').value);$('#base-url').value=p?.base_url||'';$('#api-key').value='';$('#model-id').value='';providerHint();};
function modelInput(){return {id:$('#saved-model').value,name:$('#model-name').value,provider:$('#provider').value,base_url:$('#base-url').value,api_key:$('#api-key').value,model:$('#model-id').value,json_mode:$('#json-mode').checked};}
async function modelAction(action){const output=$('#model-result');output.classList.remove('error');output.textContent=action==='models'?'正在获取模型列表…':'正在测试接口和结构化输出…';for(const id of ['fetch-models','test-model'])$('#'+id).disabled=true;try{const result=await post('/api/settings/'+action,modelInput());if(action==='models'){$('#available-models').replaceChildren();for(const id of result.models){const o=el('option');o.value=id;$('#available-models').append(o);}if(!$('#model-id').value&&result.models.length)$('#model-id').value=result.models[0];output.textContent='获取到 '+result.models.length+' 个模型，可在“模型 ID”中选择。';}else output.textContent=result.message;}catch(error){output.classList.add('error');output.textContent=error.message+(action==='models'?'；供应商可能不提供兼容模型列表，请直接填写控制台提供的模型 ID。':'');}finally{for(const id of ['fetch-models','test-model'])$('#'+id).disabled=false;}}
$('#fetch-models').onclick=()=>modelAction('models');$('#test-model').onclick=()=>modelAction('test');
$('#model-form').onsubmit=async e=>{e.preventDefault();try{const result=await post('/api/settings/model',modelInput());$('#api-key').value='';await loadSettings(result.id);$('#model-dialog').close();notify('模型配置已保存并选用。可先测试连接，再编写正文。');}catch(error){$('#model-result').textContent=error.message;$('#model-result').classList.add('error');}};
$('#generation-scope').onchange=()=>$('#chapter-checks').classList.toggle('hidden',$('#generation-scope').value!=='selected');
for(const radio of document.querySelectorAll('input[name=mode]'))radio.onchange=()=>$('#outline-notice').classList.toggle('hidden',document.querySelector('input[name=mode]:checked').value!=='outline');
function sectionId(section){return section.id||section.title.match(/^\d+/)?.[0]||'';}
function buildChapterChecks(items){if(report&&report.template_sha256!==template?.sha256)items=null;$('#chapter-checks').replaceChildren();const sections=items||template.headings.filter(h=>h.level===1).map(h=>({title:h.text}));for(const section of sections){const label=el('label');const c=el('input');c.type='checkbox';c.value=sectionId(section);c.disabled=!!report?.chapter_workflow?.[c.value]?.locked;label.append(c,document.createTextNode(section.title));$('#chapter-checks').append(label);}$('#chapter-checks').classList.toggle('hidden',$('#generation-scope').value!=='selected');}
async function beginGeneration(){if(dirtyFileForms.size||dirtyAssetForms.size){showView('materials');throw new Error('请先保存资料元数据和图件设置，再生成报告');}const use_llm=document.querySelector('input[name=mode]:checked').value==='llm';if(use_llm&&!selectedModel()){openModelSettings();notify('先保存一个模型配置，即可编写正文');return;}if(editorDirty)await saveSection();const fields=readFacts();const missing=fields.filter(f=>['company','project'].includes(f.key)&&!f.value.trim());if(missing.length){showView('materials');$('#facts-card').scrollIntoView({behavior:'smooth'});throw new Error('请填写：'+missing.map(f=>current.fields.find(x=>x.key===f.key).label).join('、'));}const unchecked=fields.filter(f=>f.value.trim()&&!f.confirmed);if(unchecked.length){$('#unconfirmed-list').replaceChildren();for(const f of unchecked)$('#unconfirmed-list').append(el('li',current.fields.find(x=>x.key===f.key).label+'：'+f.value));$('#review-dialog').showModal();return;}await launchGeneration();}
async function launchGeneration(){await saveFacts();const use_llm=document.querySelector('input[name=mode]:checked').value==='llm';const chosen=[...$('#chapter-checks').querySelectorAll('input:checked')].map(c=>c.value);if($('#generation-scope').value==='selected'&&!chosen.length)throw new Error('请在“本次处理范围”下勾选至少一个要重写的章节');let answers='',answerChapter='';if(materialsPlan){const blocks=[...$('#materials-advisor .material-answer')].map((field,index)=>({item:materialsPlan.requests[index],answer:field.value.trim()})).filter(x=>x.answer);if(blocks.length){answerChapter=materialsPlan.chapter_id;if(!chosen.includes(answerChapter))throw new Error('资料答复属于“'+materialsPlan.chapter+'”，请勾选该章后再生成');answers=blocks.map(x=>'需要补充的事项：'+x.item.ask+'\n用户答复（仍需依据核验）：'+x.answer).join('\n\n');}}const prompt=chosen.length===1?(chapterPrompts[chosen[0]]||''):'';await post(endpoint('generate'),{use_llm,model_id:selectedModel(),instructions:[$('#instructions').value.trim(),prompt].filter(Boolean).join('\n\n'),...(answers?{supplement_answers:answers,supplement_chapter:answerChapter}:{}),...($('#generation-scope').value==='selected'?{chapter_ids:chosen}:{})});await refresh();}
$('#generate').onclick=async()=>{try{pendingSubsections=null;await beginGeneration();}catch(error){notify(error.message);}};
$('#cancel-generation').onclick=async()=>{try{await post(endpoint('cancel'));await refresh();}catch(error){notify(error.message);}};
$('#return-facts').onclick=()=>{$('#review-dialog').close();showView('materials');$('#facts-card').scrollIntoView({behavior:'smooth'});};
$('#confirm-generate').onclick=async()=>{try{confirmFilled();$('#review-dialog').close();await launchGeneration();}catch(error){notify(error.message);}};
async function loadReport(){const result=await api(endpoint('report'));report=result.report;if(report)report._workflow_revision=current.data_revision;loadedVersion=current.report_version;editorDirty=false;$('#editor-content').classList.toggle('hidden',!report);$('#editor-empty').classList.toggle('hidden',!!report);if(!report)return;if(!dirtyAssetForms.size)renderAssets(current.files);currentChapter=Math.min(currentChapter,report.sections.length-1);$('#editor-chapter').replaceChildren();for(let i=0;i<report.sections.length;i++){const o=el('option',report.sections[i].title);o.value=String(i);$('#editor-chapter').append(o);}$('#editor-chapter').value=String(currentChapter);$('#draft-mode').textContent=['outline','evidence_outline'].includes(report.mode)?'编写提纲 · 尚未智能成稿':report.quality_checked?'智能编写 · 已过摘录检查':'旧版草稿 · 待重新编写';renderEditor();$('#downloads').replaceChildren();for(const name of ['report.docx','report.pdf','review.html','report.json'])if(current.downloads.includes(name))$('#downloads').append(download(name,{'report.pdf':'↓ 下载分页 PDF','report.docx':'↓ 导出 Word','review.html':'↓ 核对清单（可阅读）','report.json':'↓ 内容与证据 JSON'}[name]));}
function paragraphRow(item,index){const section=report.sections[currentChapter];const block=el('div',undefined,'paragraph-block');if(index!==null)block.dataset.originalIndex=String(index);const select=el('select');select.setAttribute('aria-label','段落所属标题');for(const heading of [section.title,...section.subheadings]){const o=el('option',heading);o.value=heading;o.selected=heading===(item.heading||section.title);select.append(o);}select.onchange=()=>editorDirty=true;const text=el('textarea');text.value=item.text||'';text.rows=Math.max(3,Math.min(12,Math.ceil(text.value.length/60)));text.oninput=()=>{editorDirty=true;};const actions=el('div',undefined,'paragraph-actions');actions.append(el('small',item.human_edited?'人工修改的段落':'可直接修改，出处独立保留'),button('移除此段',()=>{block.remove();editorDirty=true;$('#editor-content').dispatchEvent(new Event('input',{bubbles:true}));if(typeof drawReadingView==='function')drawReadingView();}));if(typeof showParagraphSources==='function')actions.append(button('查看来源',()=>showParagraphSources({...item,text:text.value})));block.append(select,text,actions);return block;}
function renderEditor(){const section=report.sections[currentChapter];$('#paragraph-editor').replaceChildren();section.paragraphs.forEach((p,i)=>$('#paragraph-editor').append(paragraphRow(p,i)));if(!section.paragraphs.length)$('#paragraph-editor').append(el('p','本章还没有正文，可以补充段落，或选择本章让模型编写。','muted'));$('#table-editor').replaceChildren();for(let ti=0;ti<section.tables.length;ti++){const t=section.tables[ti];const box=el('div',undefined,'editor-table');box.dataset.tableIndex=String(ti);box.append(el('h3',t.caption));const table=el('table');for(let ri=-1;ri<t.rows.length;ri++){const tr=el('tr');const row=ri===-1?t.headers:t.rows[ri];for(let ci=0;ci<row.length;ci++){const cell=el(ri===-1?'th':'td');const input=el('textarea');input.value=row[ci];input.dataset.row=String(ri);input.dataset.col=String(ci);input.setAttribute('aria-label',t.caption+(ri===-1?'表头':'第'+(ri+1)+'行')+'第'+(ci+1)+'列');input.oninput=()=>editorDirty=true;cell.append(input);tr.append(cell);}table.append(tr);}box.append(table);box.append(button('＋ 增加一行',()=>{const ri=table.querySelectorAll('tr').length-1;const tr=el('tr');for(let ci=0;ci<t.headers.length;ci++){const td=el('td');const input=el('textarea');input.dataset.row=String(ri);input.dataset.col=String(ci);input.setAttribute('aria-label',t.caption+'新增行第'+(ci+1)+'列');input.oninput=()=>editorDirty=true;td.append(input);tr.append(td);}table.append(tr);editorDirty=true;}));$('#table-editor').append(box);}$('#chapter-review').replaceChildren();for(const t of [...section.missing,...section.review])$('#chapter-review').append(el('li',t));const trace=section.agent_trace||[];const traceList=$('#agent-trace');if(traceList){traceList.replaceChildren(...trace.map(item=>el('li',item.agent+'：'+item.status)));$('#agent-trace-panel')?.classList.toggle('hidden',!trace.length);}}
$('#editor-chapter').onchange=async()=>{const next=Number($('#editor-chapter').value);try{if(editorDirty)await saveSection();currentChapter=next;$('#editor-chapter').value=String(next);renderEditor();}catch(error){$('#editor-chapter').value=String(currentChapter);notify(error.message);}};
$('#add-paragraph').onclick=()=>{if(!report)return;const row=paragraphRow({text:''},null);$('#paragraph-editor').append(row);row.querySelector('textarea').focus();editorDirty=true;};
async function saveSection(){if(!report)return;const section=report.sections[currentChapter];const paragraphs=[...$('#paragraph-editor').querySelectorAll('.paragraph-block')].map(row=>({text:row.querySelector('textarea').value,heading:row.querySelector('select').value,...(row.dataset.originalIndex!==undefined?{original_index:Number(row.dataset.originalIndex)}:{})}));const tables=section.tables.map(t=>({...t,headers:[...t.headers],rows:t.rows.map(r=>[...r])}));for(const box of $('#table-editor').querySelectorAll('.editor-table')){const t=tables[Number(box.dataset.tableIndex)];for(const input of box.querySelectorAll('textarea')){const row=Number(input.dataset.row),col=Number(input.dataset.col);if(row===-1)t.headers[col]=input.value;else{if(!t.rows[row])t.rows[row]=Array(t.headers.length).fill('');t.rows[row][col]=input.value;}}}await post(endpoint('edit'),{base_version:current.report_version,sections:[{title:section.title,paragraphs,tables}]});editorDirty=false;loadedVersion=null;await refresh();notify('修改已暂存编辑区；完成本轮编辑后统一保存版本');}
$('#save-section').onclick=async()=>{try{await saveSection();}catch(error){notify(error.message);}};
function renderHistory(records){$('#history-list').replaceChildren();if(!records.length){$('#history-list').append(el('p','生成第一版后，版本会记录在这里。','empty-small'));return;}for(let i=0;i<records.length;i++){const v=records[i];const row=el('div',undefined,'history-row');const info=el('div');const kind={legacy:'升级前草稿',generation:'生成 / 修订',edit:'手工编辑',restore:'历史恢复',assembly:'最终组稿'}[v.kind]||v.kind;info.append(el('strong',(i===0?'当前 · ':'')+kind),el('p',v.description||'报告版本'),el('small',new Date(v.created_at).toLocaleString()+' · '+(v.model_name||(['outline','evidence_outline'].includes(v.mode)?'编写提纲':'保留版本'))));const actions=el('div',undefined,'history-actions');actions.append(download('report.docx','下载此版 Word',v.id),download('review.html','核对清单',v.id));if(v.pdf_ready)actions.append(download('report.pdf','下载此版 PDF',v.id));if(i>0)actions.append(button('恢复为新版本',async()=>{if(editorDirty)await saveSection();if(!confirm('将此版本恢复为当前草稿？现有版本仍会保留。'))return;await post(endpoint('restore'),{version:v.id,base_version:current.report_version});loadedVersion=null;await refresh();showView('draft');notify('已恢复，所有历史版本均保留');}));row.append(info,actions);$('#history-list').append(row);}}
window.addEventListener('beforeunload',e=>{if(factsDirty||editorDirty){e.preventDefault();e.returnValue='';}});
// The small pure preview module can be retried if a static request was interrupted.
let previewRuntimeLoading=null;
function ensurePreviewRuntime(){
 const ready=()=>typeof reportPreviewOrder==='function'&&typeof reportEditorHeadingInScope==='function'&&typeof documentImagePreviewPath==='function';
 if(ready())return Promise.resolve();
 if(previewRuntimeLoading)return previewRuntimeLoading;
 previewRuntimeLoading=new Promise((resolve,reject)=>{const script=document.createElement('script');script.src='/report-preview.js?recovery=1';
  const fail=()=>{previewRuntimeLoading=null;script.remove();reject(new Error('报告预览组件加载失败，请刷新页面重试；已有正文和版本保留。'));};
  script.onload=()=>ready()?resolve():fail();script.onerror=fail;document.head.append(script);
 });
 return previewRuntimeLoading;
}
async function init(){try{await ensurePreviewRuntime();service=await api('/api/status');if(typeof ensureDocumentCatalog==='function')ensureDocumentCatalog().catch(()=>{});if(service.demo_mode){document.title='Demo 测试版 · 安设智编';$('.header-tags>span.tag').textContent='Demo 测试版 · 非最终版本';}template=await api('/api/template');await loadSettings();buildChapterChecks();$('#pdf-state').textContent=service.pdf_ready?(service.ocr_ready?'PDF 文字不足的页面会尝试本地 OCR，识别结果请对照原件核对。':'文本型 PDF 可读取。请初始化项目环境以启用扫描页 OCR。'):'PDF 依赖未安装，请使用更新后的启动入口。';$('#map-state').textContent=service.map_ready?'输入地址并确认匹配位置后获取地图。':'地图服务未配置，也可直接上传已有位置图。';const projects=await listProjects();const saved=localStorage.getItem('safety-selected');if(projects.length)await selectProject(projects.some(p=>p.id===saved)?saved:projects[0].id);}catch(error){if($('#login').classList.contains('hidden'))notify(error.message);}finally{const splash=$('#splash');splash.classList.add('splash-hidden');setTimeout(()=>splash.remove(),350);}}
const renderEditorBase=renderEditor;
renderEditor=function(){renderEditorBase();if(!report)return;let notice=$('#chapter-generation-warning');if(!notice){notice=el('div',undefined,'inline-notice hidden');notice.id='chapter-generation-warning';$('#paragraph-editor').before(notice);}const section=report.sections[currentChapter];const failure=(report.generation_errors||[]).find(item=>item.title===section.title);if(failure||section.generation_error||section.needs_rewrite||section.generation_status==='failed'||section.generation_status==='not_generated'){notice.textContent=failure?'本章本次调用模型失败，当前显示的是旧版内容，尚未完成本次改写。失败原因：'+failure.error:section.generation_error?'本章待复核，导出时保留现有草稿。原因是'+section.generation_error:section.generation_status==='not_generated'?'本章尚未生成，请在上方选择本章继续逐章编写。':'本章仍需复核，草稿按已保存内容导出。';notice.classList.remove('hidden');}else{notice.textContent='';notice.classList.add('hidden');}if(report.mode==='llm'){if(report.status==='partial')$('#draft-mode').textContent='智能编写 · 部分章节失败，可逐章重试';else if(report.status==='in_progress')$('#draft-mode').textContent='逐章编写 · 当前报告尚未完成';else if(report.quality_checked)$('#draft-mode').textContent='智能编写 · 全部章节已通过检查';else $('#draft-mode').textContent='智能编写 · 本次选择章节已保存';}};
// All deferred preview/editor modules must finish before project data can render.
document.addEventListener('DOMContentLoaded',()=>{if(!document.body.classList.contains('unified-platform'))init();},{once:true});
const versionTicker=setInterval(()=>{if(service?.version){const badge=$('.header-tags .tag:last-child');if(badge)badge.textContent='v'+service.version;clearInterval(versionTicker);}},50);
const chapterUiStyle=document.createElement('style');chapterUiStyle.textContent='.chapter-structure-actions{display:flex;gap:8px;flex-wrap:wrap;margin-left:auto}.materials-advisor{margin:18px 0;padding:18px;background:#f8faf7;border:1px solid #dfe8df;border-radius:8px}.materials-advisor h3{font-size:14px}.materials-advisor .material-request{margin:12px 0;padding:14px;background:white;border:1px solid #e5ebe5;border-radius:6px}.material-request strong,.material-request small{display:block;line-height:1.8}.material-request p{font-size:12px;line-height:1.8}.material-answer{margin-top:8px;font-size:12px;line-height:1.7}.chapter-structure-actions .danger{background:#fff0ee;color:#963f37}.materials-advisor>small{display:block;line-height:1.8;color:#7a8e81}';document.head.append(chapterUiStyle);

function ensureChapterControls(){if(!report)return;const section=report.sections[currentChapter];const ident=sectionId(section);const toolbar=$('#editor-card .editor-toolbar');if(!$('#rewrite-current')){toolbar.append(button('按本章提示词重写',rewriteCurrentChapter,'primary'));toolbar.append(button('询问本章缺少什么资料',askForMaterials));}let promptBox=$('#chapter-prompt-box');if(!promptBox){promptBox=el('label','本章修改要求（自然语言）','block-label');promptBox.id='chapter-prompt-box';const input=el('textarea');input.id='chapter-prompt';input.rows=3;input.maxLength=4000;input.placeholder='例如：结合新增的总平面图，重写本章选址与周边环境分析；保留已核实数据，缺少的信息列为待补充。';promptBox.append(input);$('#paragraph-editor').before(promptBox);input.oninput=()=>{chapterPrompts[input.dataset.chapterId]=input.value;};}const promptInput=$('#chapter-prompt');promptInput.dataset.chapterId=ident;promptInput.value=chapterPrompts[ident]||'';let panel=$('#materials-advisor');if(!panel){panel=el('section',undefined,'materials-advisor hidden');panel.id='materials-advisor';$('#paragraph-editor').before(panel);}const heading=$('#editor-card .card-heading');if(!$('#chapter-structure-actions')){const actions=el('div',undefined,'chapter-structure-actions');actions.id='chapter-structure-actions';actions.append(button('＋ 新增章节',addCustomChapter));actions.append(button('删除本章',deleteCurrentChapter,'danger'));heading.append(actions);}}
async function rewriteCurrentChapter(){pendingSubsections=null;const section=report.sections[currentChapter];const ident=sectionId(section);$('#generation-scope').value='selected';$('#chapter-checks').classList.remove('hidden');for(const box of $('#chapter-checks').querySelectorAll('input'))box.checked=box.value===ident;if(!chapterPrompts[ident]?.trim())notify('本章提示词为空，将按资料和现有质量缺项重新编写');await beginGeneration();}
async function askForMaterials(){if(!report)return;if(!selectedModel()){openModelSettings();notify('请先配置并选择模型');return;}if(editorDirty)await saveSection();const section=report.sections[currentChapter];const ident=sectionId(section);$('#generation-scope').value='selected';$('#chapter-checks').classList.remove('hidden');for(const box of $('#chapter-checks').querySelectorAll('input'))box.checked=box.value===ident;const panel=$('#materials-advisor');panel.classList.remove('hidden');panel.replaceChildren(el('p','正在根据本章缺项、审阅事项和已关联资料整理清单…','muted'));try{const result=await post(endpoint('materials-plan'),{chapter_id:ident,model_id:selectedModel()});materialsPlan={...result,chapter_id:ident,baseVersion:current.report_version};renderMaterialsPlan();}catch(error){panel.replaceChildren(el('p',error.message,'error'));}}
function renderMaterialsPlan(){const panel=$('#materials-advisor');panel.replaceChildren();panel.append(el('h3','本章资料补充清单 · '+materialsPlan.chapter));if(materialsPlan.note)panel.append(el('p',materialsPlan.note,'muted'));panel.append(el('p',materialsPlan.can_draft_now?'现有材料可以先形成有限草稿；以下补充项可提升完整度。':'建议先处理“必须”项，再重写本章。可上传文件，也可在每项下填写已确认的信息。','muted'));for(const item of materialsPlan.requests){const card=el('article',undefined,'material-request');card.append(el('strong','【'+item.priority+'】'+item.subheading));card.append(el('p',item.ask));card.append(el('small','需要包含：'+item.include));card.append(el('small','用途：'+item.reason));if(item.examples.length)card.append(el('small','可上传：'+item.examples.join('、')));const answer=el('textarea');answer.className='material-answer';answer.dataset.chapterId=materialsPlan.chapter_id;answer.dataset.ask=item.ask;answer.value=savedAnswers.get(item.chapter_id+'\n'+item.ask)||'';answer.rows=2;answer.maxLength=2000;answer.placeholder='如果暂时没有文件，可填写已确认的事实；模型会将其标记为待核实。';answer.setAttribute('aria-label',item.subheading+'补充答复');card.append(answer);panel.append(card);}if(!materialsPlan.requests.length)panel.append(el('p','模型未发现新的资料请求；仍请核对本章待补充与核对事项。','muted'));panel.append(el('small','本清单是模型给出的准备建议，不是法规要求清单。上传资料后请点击“读取新增资料”，再按本章重写。用户填写的答复会作为待核实证据传给模型。','muted'));}
async function addCustomChapter(){const title=prompt('请输入新增章节标题（例如：项目特殊风险补充分析）');if(title===null)return;await post(endpoint('edit'),{base_version:current.report_version,sections:[],add_chapter:title});loadedVersion=null;currentChapter=report.sections.length;await refresh();showView('draft');notify('已新增章节，可补充正文或填写提示词后重写');}
async function deleteCurrentChapter(){const section=report.sections[currentChapter];if(!confirm('确定删除“'+section.title+'”？删除会影响导出的报告结构，并作为新版本保存。'))return;await post(endpoint('edit'),{base_version:current.report_version,sections:[],delete_chapter_ids:[sectionId(section)]});currentChapter=Math.max(0,currentChapter-1);loadedVersion=null;materialsPlan=null;await refresh();notify('章节已删除，历史版本仍可恢复');}
function mountChapterReviewPanel(id){
  const existing=$('#'+id);
  if(existing)return existing;
  const panel=el('details',undefined,'evidence-panel');
  panel.id=id;
  const host=$('.chapter-assistant')||$('#editor-content');
  host?.append(panel);
  return panel;
}
function renderGroundedReview(){
  const section=report?.sections[currentChapter];if(!section)return;
  const box=mountChapterReviewPanel('chapter-grounded-review');
  box.replaceChildren();const rows=section.review_records||[];box.classList.toggle('hidden',!rows.length);if(!rows.length)return;
  box.append(el('summary','审稿原句与证据（'+rows.length+' 条）'),el('p','引句核对与模型复核不等于专业审核。以下保留各轮意见及处理结果。','muted'));
  const labels={confirm:'复核确认，触发定向返修',reject:'复核驳回，未触发返修',manual:'待人工核对',unverified:'原句核验未通过',advisory:'文风建议'};
  for(const row of rows){
    const f=row.finding||{};const card=el('div',undefined,'review-card');
    card.append(el('strong','第'+((row.attempt||0)+1)+'轮 · '+(labels[row.status]||'待核对')));
    if(typeof f==='object'){
      card.append(el('p','正文位置：'+(f.target_id||'未提供')),el('p','正文原句：'+(f.draft_quote||'未提供')),el('p','证据 '+(f.evidence_id||'未提供')+' 原句：'+(f.evidence_quote||'未提供')),el('p','所述差异：'+(f.reason||'未提供')),el('p','修改建议：'+(f.suggestion||'未提供')));
    }else card.append(el('p',String(f)));
    card.append(el('p','核验结果：'+(row.reason||'')));box.append(card);
  }
}
function renderSourceReview(){const section=report?.sections[currentChapter];if(!section)return;const box=mountChapterReviewPanel('chapter-source-review');box.replaceChildren();const rows=section.source_review||[];box.classList.toggle('hidden',!rows.length);if(!rows.length)return;box.append(el('summary','本章资料筛选记录（'+rows.length+' 条）'),el('p','以下是模型提供的用途建议，不代表项目事实或法规有效性已经确认。','muted'));const list=el('ul');for(const row of rows){const label=({use:'可能相关',verify:'待核对',omit:'建议省略'})[row.decision]||'待核对';list.append(el('li',label+' · '+row.id+'：'+row.reason));}box.append(list);}
const renderEditorWithControls=renderEditor;
renderEditor=function(){renderEditorWithControls();if(!report)return;ensureChapterControls();renderSourceReview();renderGroundedReview();if(materialsPlan&&materialsPlan.baseVersion===current.report_version)renderMaterialsPlan();else if(materialsPlan){materialsPlan=null;$('#materials-advisor').classList.add('hidden');}};
const ensureChapterControlsBase=ensureChapterControls;
ensureChapterControls=function(){ensureChapterControlsBase();const toolbar=$('#editor-card .editor-toolbar');for(const node of toolbar.querySelectorAll('button')){if(node.textContent==='按本章提示词重写')node.id='rewrite-current';if(node.textContent==='询问本章缺少什么资料')node.id='ask-materials';}};
const askForMaterialsBase=askForMaterials;
askForMaterials=async function(){const control=$('#ask-materials');if(control)control.disabled=true;try{await askForMaterialsBase();}finally{if(control)control.disabled=false;}};
const renderMaterialsPlanBase=renderMaterialsPlan;
renderMaterialsPlan=function(){renderMaterialsPlanBase();const panel=$('#materials-advisor');if(panel&&!panel.classList.contains('hidden'))panel.append(el('small','生成清单时会向当前所选模型发送本章标题、缺项、核对事项和少量相关资料片段；此操作不生成或保存报告版本。','muted'));};
const rewriteCurrentChapterBase=rewriteCurrentChapter;
rewriteCurrentChapter=async function(){if(editorDirty)await saveSection();await rewriteCurrentChapterBase();};
const launchGenerationBase=launchGeneration;
launchGeneration=async function(){if(materialsPlan){const count=[...$('#materials-advisor .material-answer')].filter(x=>x.value.trim()).length;if(count&&$('#generation-scope').value!=='selected')throw new Error('资料顾问答复只针对本章，请选择“只生成或重写所选章节”以避免全文重写');const size=[...$('#materials-advisor .material-answer')].reduce((sum,x)=>sum+x.value.trim().length,0);if(size>7000)throw new Error('资料顾问答复总计过长，请压缩到 7000 字以内');}await launchGenerationBase();};
const loadReportWithChapterChecks=loadReport;
loadReport=async function(){const selectedIds=new Set([...$('#chapter-checks').querySelectorAll('input:checked')].map(box=>box.value));const scopeValue=$('#generation-scope').value;await loadReportWithChapterChecks();if(report){buildChapterChecks(report.sections);for(const box of $('#chapter-checks').querySelectorAll('input'))box.checked=selectedIds.has(box.value);$('#generation-scope').value=scopeValue;$('#chapter-checks').classList.toggle('hidden',scopeValue!=='selected');if($('#chapter-prompt')){const ident=sectionId(report.sections[currentChapter]);$('#chapter-prompt').dataset.chapterId=ident;$('#chapter-prompt').value=chapterPrompts[ident]||'';}}};
const renderWithChapterHint=render;
render=function(project){renderWithChapterHint(project);let hint=$('#chapter-scope-hint');if(!hint){hint=el('p',undefined,'muted');hint.id='chapter-scope-hint';const checks=$('#chapter-checks');if(checks)checks.after(hint);else $('#view-draft')?.prepend(hint);}hint.textContent=project.has_report?'已有报告默认按章处理。请勾选要重写的章节；全文重写会重新调用模型处理所有章节。':'新项目可先生成一章，再逐章完善。';};
// Preflight every chapter in the requested scope before spending tokens on report drafting.
launchGeneration=async function(){
 if(preflightBusy)return;
 const useLlm=document.querySelector('input[name=mode]:checked').value==='llm';
 const chosen=$('#generation-scope').value==='selected'?[...$('#chapter-checks').querySelectorAll('input:checked')].map(x=>x.value):($('#chapter-checks').querySelectorAll('input').length?[...$('#chapter-checks').querySelectorAll('input')].map(x=>x.value):[]);
 if(chosen.some(id=>report?.chapter_workflow?.[id]?.locked)){if($('#generation-scope').value==='selected')throw new Error('所选章节已锁定，请先解锁');for(let i=chosen.length-1;i>=0;i--)if(report?.chapter_workflow?.[chosen[i]]?.locked)chosen.splice(i,1);}
 if(useLlm&&!preflightApproved){
  if(!selectedModel()){openModelSettings();throw new Error('先保存一个模型配置，即可编写正文');}
  if(!chosen.length)throw new Error('请先选择本次要生成的章节');
  if(current.analysis_dirty)throw new Error('资料已变更，请先在资料页点击“读取新增资料并更新信息”');
  preflightBusy=true;$('#generate').disabled=true;
  try{
   const savedAnswers=new Map([...$('#preflight-content').querySelectorAll('.material-answer')].map(field=>[field.dataset.chapterId+'\n'+field.dataset.ask,field.value]));
   $('#preflight-content').replaceChildren();
   const projectId=selected;
   if(pendingSubsections&&chosen.some(id=>!pendingSubsections[id]))throw Error('小节改写范围与章节不一致，请重新选择');
   await post(endpoint('preflight'),{chapter_ids:chosen,model_id:selectedModel(),...(pendingSubsections?{subsections:pendingSubsections,include_descendants:$('#rewrite-include-descendants')?.checked!==false}:{})});
   let state;
   do {
    state=await api(`/api/projects/${projectId}`);
    current=state;render(state);
    if(state.busy)await new Promise(resolve=>setTimeout(resolve,1200));
   } while(state.busy);
   if(state.error)throw new Error(state.error);
   if(!state.preflight_result){notify(state.message||'资料检查已停止');return;}
   const plans=state.preflight_result.plans;
   const requests=plans.flatMap(p=>p.requests.map(item=>({...item,chapter_id:p.chapter_id,chapter:p.chapter})));
   const needsInput=requests.length>0||plans.some(p=>!p.can_draft_now);
   if(needsInput){
    materialsPlan={chapter:'本次所选章节',requests,can_draft_now:plans.every(p=>p.can_draft_now),note:plans.map(p=>p.note).filter(Boolean).join('；'),baseVersion:current.report_version};
    const panel=$('#preflight-content');panel.replaceChildren(el('h3','生成前检查发现以下资料需求'));if(pendingSubsections)panel.append(el('p','本次仅修改：'+Object.values(pendingSubsections).flat().join('、'),'muted'));
    panel.append(el('p','可逐项填写已核实的信息，也可以稍后上传材料；暂时无法提供的内容会留在报告待核查清单中。'+(materialsPlan.note?' 检查说明：'+materialsPlan.note:''),'muted'));
    if(!requests.length)panel.append(el('p','模型判断现有依据不足以支撑完整编写，但未能列出具体材料项。你可以返回补充项目资料，或暂时跳过并生成可审阅草稿。','error'));
    for(const item of requests){const card=el('article',undefined,'material-request');card.append(el('strong','【'+item.priority+'】'+item.chapter+' · '+item.subheading),el('p',item.ask),el('small','需要包含：'+item.include),el('small','用途：'+item.reason));if(item.examples.length)card.append(el('small','可上传：'+item.examples.join('、')));const answer=el('textarea');answer.className='material-answer';answer.dataset.chapterId=item.chapter_id;answer.dataset.ask=item.ask;answer.value=savedAnswers.get(item.chapter_id+'\n'+item.ask)||'';answer.rows=2;answer.maxLength=2000;answer.placeholder='填写已核实的信息；没有资料可留空并选择暂时跳过。';card.append(answer);panel.append(card);}
    $('#preflight-dialog').showModal();return;
   }
  } finally {preflightBusy=false;$('#generate').disabled=Boolean(current?.busy);}
 }
 preflightApproved=false;
 await saveFacts();
 const answers={};for(const field of document.querySelectorAll('#preflight-content .material-answer, #materials-advisor .material-answer'))if(field.value.trim()){const id=field.dataset.chapterId;if(!chosen.includes(id))throw new Error('补充答复属于其他章节，请先选中对应章节或清空答复');(answers[id]??=[]).push('需要补充的事项：'+field.dataset.ask+'\n用户答复（仍需依据核验）：'+field.value.trim());}
 const supplement_answers=Object.fromEntries(Object.entries(answers).map(([id,items])=>[id,items.join('\n\n')]));
 if(Object.values(supplement_answers).reduce((sum,value)=>sum+value.length,0)>8000)throw new Error('补充内容总计超过 8000 字，请精简后继续');
 const prompt=chosen.length===1?(chapterPrompts[chosen[0]]||''):'';
 await post(endpoint('generate'),{use_llm:useLlm,model_id:selectedModel(),...(pendingSubsections?{subsections:pendingSubsections,include_descendants:$('#rewrite-include-descendants')?.checked!==false,base_version:current.report_version}:{}),instructions:[$('#instructions').value.trim(),prompt].filter(Boolean).join('\n\n'),...(Object.keys(supplement_answers).length?{supplement_answers}:{}),...($('#generation-scope').value==='selected'?{chapter_ids:chosen}:{})});
 pendingSubsections=null;$('#preflight-dialog').close();await refresh();
};
$('#preflight-cancel').onclick=()=>{$('#preflight-dialog').close();preflightApproved=false;pendingSubsections=null;};
$('#preflight-continue').onclick=async()=>{try{preflightApproved=true;$('#preflight-dialog').close();await launchGeneration();}catch(error){preflightApproved=false;notify(error.message);}};
$('#preflight-skip').onclick=async()=>{try{for(const field of $('#preflight-content').querySelectorAll('.material-answer'))field.value='';preflightApproved=true;$('#preflight-dialog').close();await launchGeneration();}catch(error){preflightApproved=false;notify(error.message);}};
let kbEditingId='';
const kbFields=['category','title','content','source','source_url','applicability','version','effective_from','effective_to','validity_status'];
function kbPayload(){return Object.fromEntries(kbFields.map(key=>[key,$('#kb-'+key.replaceAll('_','-')).value.trim()]));}
function kbFill(record){kbEditingId=record?.id||'';for(const key of kbFields){const control=$('#kb-'+key.replaceAll('_','-'));control.value=record?.[key]||(key==='category'?(control.options[0]?.value||''):key==='validity_status'?($('#kb-category').value==='regulation'?'unknown':'not_applicable'):'');}$('#kb-editing').textContent=kbEditingId?'正在编辑：'+record.title+' · v'+record.revision+'。保存后会生成新修订并退回待审核。':'新建内容会先保存为“待审核”，不会用于报告生成。';$('#kb-save').textContent=kbEditingId?'保存新修订':'保存待审核条目';}
function kbStatusLabel(status){return {draft:'待审核',approved:'审核通过',retired:'已停用'}[status]||status;}
async function loadKnowledge(){const data=await api('/api/knowledge');$('#kb-category').replaceChildren();for(const [key,label] of Object.entries(data.categories)){const opt=el('option',label);opt.value=key;$('#kb-category').append(opt);}$('#kb-count').textContent=`${data.records.length} 条 · ${data.records.filter(r=>r.retrieval_eligible).length} 条可用于报告检索`;$('#kb-records').replaceChildren();if(!data.records.length){$('#kb-records').append(el('p','知识库还没有条目。请录入经核验的知识并审核后，才会进入报告检索。','empty-small'));return;}for(const record of data.records){const card=el('article',undefined,'evidence-item');card.append(el('strong',data.categories[record.category]+' · '+record.title+' · '+kbStatusLabel(record.status)));card.append(el('p',(record.content||'').slice(0,520)+(record.content.length>520?'…':'')));card.append(el('small',['来源：'+record.source,record.version?'版本：'+record.version:'',record.applicability?'适用范围：'+record.applicability:'',record.effective_from?'生效：'+record.effective_from:'',record.effective_to?'失效：'+record.effective_to:'',record.reviewed_by?'审核人：'+record.reviewed_by:''].filter(Boolean).join(' · ')));card.append(el('p','报告依据：'+(record.retrieval_reason||'检索资格待确认'),record.retrieval_eligible?'muted':'conflict'));if(record.status==='approved'&&record.category==='regulation'&&record.validity_status==='unknown')card.append(el('p','知识问答可解释已录入条文，并提示有效性未核验。','muted'));card.append(el('small','修订 v'+record.revision+' · '+record.updated_at));const actions=el('div',undefined,'paragraph-actions');actions.append(button('编辑',()=>{kbFill(record);$('#kb-category').closest('section').scrollIntoView({behavior:'smooth',block:'start'});$('#kb-title').focus({preventScroll:true});notify('已载入条目，请修改并保存。');}));if(record.status!=='approved'||(record.category==='regulation'&&record.validity_status==='unknown'))actions.append(button('审核通过并启用',async()=>{const reviewer=prompt('请核对来源、适用范围及版本有效性后填写审核人。此次审核即确认可使用；法规的未核验状态将一并确认为现行有效，无需另选。');if(!reviewer?.trim())return;await post('/api/knowledge/'+record.id+'/status',{status:'approved',reviewed_by:reviewer.trim(),confirm_use:true});await loadKnowledge();notify('条目已审核通过并加入知识检索');}));if(record.status!=='retired')actions.append(button('停用',async()=>{if(!confirm('停用后将不再参与检索，历史版本会保留。确定继续？'))return;await post('/api/knowledge/'+record.id+'/status',{status:'retired'});await loadKnowledge();}));if(record.status==='retired')actions.append(button('恢复为待审核',async()=>{await post('/api/knowledge/'+record.id+'/status',{status:'draft'});await loadKnowledge();}));const remove=button('删除',()=>deleteKnowledgeRecord(record,remove),'danger knowledge-delete');remove.setAttribute('aria-label','删除知识：'+record.title);actions.append(remove);card.dataset.knowledgeId=record.id;card.append(actions);$('#kb-records').append(card);}}
const deletingKnowledge = new Set();
async function deleteKnowledgeRecord(record, control) {
  if (deletingKnowledge.has(record.id)) return;
  if (!confirm('确定删除“'+record.title+'”？\n\n删除后将从知识库列表移除，不再参与后续问答和报告检索。历史报告中的既有引用不会自动修改。系统保留删除记录用于追溯。')) return;
  deletingKnowledge.add(record.id); if (control) control.disabled = true;
  try {
    await post('/api/knowledge/'+record.id+'/delete', {revision:record.revision});
  } catch (error) { notify('未能删除：'+error.message); return; }
  finally { deletingKnowledge.delete(record.id); if (control) control.disabled = false; }
  document.dispatchEvent(new CustomEvent('knowledge-record-deleted', {detail:{id:record.id}}));
  if (kbEditingId === record.id) { kbFill(null); $('#kb-message').classList.add('hidden'); }
  for (const row of document.querySelectorAll('#kb-records > [data-knowledge-id], .studio-row[data-knowledge-id]')) if (row.dataset.knowledgeId === record.id) row.remove();
  $('#kb-search-results').replaceChildren(); $('#kb-search-meta').textContent = '知识库已更新，请重新检索。';
  try { await loadKnowledge(); notify('已删除“'+record.title+'”，不再参与后续知识检索。'); }
  catch (error) { notify('条目已删除；列表刷新未完成，请刷新页面：'+error.message); }
}
$('#kb-save').onclick=async()=>{try{const payload=kbPayload();const path=kbEditingId?'/api/knowledge/'+kbEditingId+'/update':'/api/knowledge';await post(path,payload);kbFill(null);$('#kb-message').textContent='已保存为待审核条目；请核对内容、来源、适用范围和有效期后再批准。';$('#kb-message').classList.remove('hidden');await loadKnowledge();}catch(error){notify(error.message);}};
$('#kb-clear').onclick=()=>{kbFill(null);$('#kb-message').classList.add('hidden');};
$('#kb-category').onchange=()=>{$('#kb-validity-status').value=$('#kb-category').value==='regulation'?'unknown':'not_applicable';};
$('#kb-search').onclick=async()=>{try{const query=$('#kb-query').value.trim();const result=await api('/api/knowledge/search?q='+encodeURIComponent(query)+'&limit=12');$('#kb-search-results').replaceChildren();$('#kb-search-meta').textContent='检索方式：'+({hybrid_qdrant_rrf:'关键词 + 语义向量 + RRF 融合',keyword_fallback:'关键词回退（语义索引未就绪）',empty:'知识库暂无已审核条目'}[result.retrieval_mode]||result.retrieval_mode)+' · 仅审核通过、当前有效的知识参与。';if(!result.results.length)$('#kb-search-results').append(el('p','没有找到可用的已审核条目。','empty-small'));for(const item of result.results){const card=el('div',undefined,'evidence-item');card.append(el('strong',item.source+' · '+item.locator),el('p',item.text),el('small',['适用范围：'+(item.applicability||'未注明'),'来源：'+(item.source_document||'未注明'),'有效状态：'+(item.validity_status||'未注明'),item.effective_from?'生效：'+item.effective_from:'',item.effective_to?'失效：'+item.effective_to:'','审核人：'+(item.reviewed_by||'未记录')].filter(Boolean).join(' · ')));if(item.source_url){const link=el('a','打开原始来源');link.href=item.source_url;link.target='_blank';link.rel='noopener noreferrer';card.append(link);}$('#kb-search-results').append(card);}}catch(error){notify(error.message);}};
$('#kb-query').onkeydown=event=>{if(event.key==='Enter'){event.preventDefault();$('#kb-search').click();}};
let measureEditingId='';
function clearMeasureForm(){measureEditingId='';for(const id of ['measure-source-file','measure-source-locator','measure-recommendation','measure-response','measure-reviewer'])$('#'+id).value='';$('#measure-disposition').value='pending';$('#measure-section').value=(template?.headings||[]).find(h=>h.level===1&&h.text.includes('采纳'))?.text||'';$('#measure-editing').textContent='每条决定项必须能回溯到原建议；已采纳项需填写具体设计落实内容。';$('#measure-save').textContent='保存建议';}
function fillMeasureForm(item){measureEditingId=item.id;$('#measure-source-file').value=item.source_file;$('#measure-source-locator').value=item.source_locator;$('#measure-recommendation').value=item.recommendation;$('#measure-disposition').value=item.disposition;$('#measure-response').value=item.design_response;$('#measure-section').value=item.report_section;$('#measure-reviewer').value=item.reviewed_by;$('#measure-editing').textContent='正在编辑该建议，当前修订 v'+item.revision+'；保存后会保留旧版本记录。';$('#measure-save').textContent='保存修订';}
async function loadMeasures(){if(!selected||!$('#measure-list'))return;try{const result=await api(endpoint('measures'));$('#measure-list').replaceChildren();if(!result.items.length){$('#measure-list').append(el('p','尚无建议条目。可以手工添加，或将安全条件综合分析报告标记为对应资料类型后抽取候选。','empty-small'));return;}for(const item of result.items){const card=el('article',undefined,'evidence-item');card.append(el('strong','['+({pending:'待确认',adopted:'采纳',partial:'部分采纳',not_adopted:'未采纳',not_applicable:'不适用'}[item.disposition]||item.disposition)+'] '+item.recommendation),el('p','来源：'+item.source_file+' · '+item.source_locator),el('small','设计落实/理由：'+(item.design_response||'待填写')+' · 报告位置：'+(item.report_section||'未指定')+' · 确认人：'+(item.reviewed_by||'待确认')));card.append(button('编辑',()=>fillMeasureForm(item)));$('#measure-list').append(card);}}catch(error){if(!/项目不存在/.test(error.message))notify(error.message);}}
$('#measure-save').onclick=async()=>{try{const payload={...(measureEditingId?{id:measureEditingId}:{}),recommendation:$('#measure-recommendation').value,source_file:$('#measure-source-file').value,source_locator:$('#measure-source-locator').value,source_evidence_id:'',disposition:$('#measure-disposition').value,design_response:$('#measure-response').value,report_section:$('#measure-section').value,reviewed_by:$('#measure-reviewer').value};await post(endpoint('measures'),payload);clearMeasureForm();dirtyLedgers.delete('measures');await loadMeasures();notify('安全建议已保存');}catch(error){notify(error.message);}};
$('#measure-clear').onclick=()=>{clearMeasureForm();dirtyLedgers.delete('measures');};
$('#extract-measures').onclick=async()=>{if(!selectedModel()){openModelSettings();notify('先选择模型以抽取待核对的建议候选');return;}const button=$('#extract-measures');button.disabled=true;try{const result=await post(endpoint('measures'),{operation:'extract',model_id:selectedModel()});await loadMeasures();notify('已新增 '+result.count+' 条待确认建议候选，请逐条核对原文和出处');}catch(error){notify(error.message);}finally{button.disabled=false;}};
const selectProjectWithMeasures=selectProject;
selectProject=async function(id){await selectProjectWithMeasures(id);await loadMeasures();};

// Professionally reviewed calculation records are auditable evidence, never model-computed values.
let calculationEditingId='';
const calcTextFields=['title','source_rule','rule_version','rule_clause','rule_validity_status','rule_checked_date','formula','steps','result','result_unit','assumptions','reviewer','review_note','report_section'];
function addCalculationInputRow(row={}){const box=el('div',undefined,'calc-input-row');for(const [key,placeholder] of [['name','参数名称'],['value','数值或判定内容'],['unit','单位/类别'],['source_file','来源文件'],['source_locator','页码/段落/表格行'],['evidence_id','证据 ID（可选）']]){const input=el('input');input.className='calc-input-'+key;input.placeholder=placeholder;input.value=row[key]||'';input.setAttribute('aria-label',placeholder);box.append(input);}box.append(button('移除',()=>box.remove(),'secondary'));$('#calc-inputs').append(box);}
function clearCalculationForm(){calculationEditingId='';for(const key of calcTextFields)$('#calc-'+key.replaceAll('_','-')).value='';$('#calc-rule-validity-status').value='unknown';$('#calc-kind').value='hazard_identification';$('#calc-status').value='draft';$('#calc-inputs').replaceChildren();addCalculationInputRow();$('#calc-editing').textContent='人工记录或使用上方辅助计算工具后，请逐项核验依据、输入和结果。';$('#calc-save').textContent='保存计算记录';}
function fillCalculationForm(item){calculationEditingId=item.id;$('#calc-kind').value=item.kind;$('#calc-status').value=item.status;for(const key of calcTextFields)$('#calc-'+key.replaceAll('_','-')).value=item[key]||'';$('#calc-inputs').replaceChildren();for(const row of item.inputs)addCalculationInputRow(row);if(!item.inputs.length)addCalculationInputRow();$('#calc-editing').textContent='正在编辑记录，修订 v'+item.revision+'；保存将保留历史。';$('#calc-save').textContent='保存修订';$('#calculations-card').scrollIntoView({behavior:'smooth',block:'start'});}
async function loadCalculations(){if(!selected||!$('#calc-list'))return;try{const data=await api(endpoint('calculations'));$('#calc-list').replaceChildren();if(!data.items.length){$('#calc-list').append(el('p','尚无分析或计算记录。可以先建立待复核记录；复核通过后才能作为报告证据。','empty-small'));return;}const stateLabel={draft:'待复核',reviewed:'专业复核通过',rejected:'复核不通过'};for(const item of data.items){const card=el('article',undefined,'evidence-item');card.append(el('strong','['+(stateLabel[item.status]||item.status)+'] '+(data.kinds[item.kind]||item.kind)+' · '+item.title));card.append(el('p','依据：'+(item.source_rule||'待填写')+' '+(item.rule_version||'')+' '+(item.rule_clause||'')));card.append(el('p','公式/方法：'+(item.formula||'待专业人员填写')+'；结果：'+(item.result||'待复核')+' '+(item.result_unit||'')));card.append(el('small','输入 '+item.inputs.length+' 项 · 复核人：'+(item.reviewer||'未填写')+' · 报告章节：'+(item.report_section||'未指定')+' · 修订 v'+item.revision));card.append(button('编辑',()=>fillCalculationForm(item)));$('#calc-list').append(card);}}catch(error){if(!/项目不存在/.test(error.message))notify(error.message);}}
$('#calc-add-input').onclick=()=>addCalculationInputRow();
$('#calc-clear').onclick=()=>{clearCalculationForm();dirtyLedgers.delete('calculations');};
$('#calc-save').onclick=async()=>{try{const inputs=[...$('#calc-inputs').querySelectorAll('.calc-input-row')].map(row=>Object.fromEntries(['name','value','unit','source_file','source_locator','evidence_id'].map(key=>[key,row.querySelector('.calc-input-'+key).value.trim()]))).filter(row=>Object.values(row).some(Boolean));const payload={...(calculationEditingId?{id:calculationEditingId}:{}),kind:$('#calc-kind').value,status:$('#calc-status').value,inputs,...Object.fromEntries(calcTextFields.map(key=>[key,$('#calc-'+key.replaceAll('_','-')).value.trim()]))};await post(endpoint('calculations'),payload);clearCalculationForm();dirtyLedgers.delete('calculations');await loadCalculations();notify('专业分析/计算记录已保存');}catch(error){notify(error.message);}};
const selectProjectWithCalculations=selectProject;
selectProject=async function(id){await selectProjectWithCalculations(id);await loadCalculations();};
if($('#calc-inputs')&&!$('#calc-inputs').children.length)addCalculationInputRow();
function addMajorMaterialRow(item={}){const row=el('div',undefined,'major-material-row');for(const [key,placeholder] of [['name','化学品名称（已核对分类）'],['quantity_t','实际存在量 q（t）'],['quantity_source_file','q 来源文件'],['quantity_source_locator','q 来源位置'],['critical_t','临界量 Q（t）'],['critical_source_file','Q 来源标准/文件'],['critical_source_locator','Q 表号/条款']]){const input=el('input');input.className='major-'+key;input.placeholder=placeholder;input.value=item[key]||'';input.setAttribute('aria-label',placeholder);row.append(input);}row.append(button('移除',()=>row.remove()));$('#major-materials').append(row);}
if($('#major-materials')&&!$('#major-materials').children.length)addMajorMaterialRow();
$('#major-add-material').onclick=()=>addMajorMaterialRow();
$('#major-calculate').onclick=async()=>{const button=$('#major-calculate');button.disabled=true;$('#major-result').classList.add('hidden');try{const materials=[...$('#major-materials').querySelectorAll('.major-material-row')].map(row=>Object.fromEntries(['name','quantity_t','quantity_source_file','quantity_source_locator','critical_t','critical_source_file','critical_source_locator'].map(key=>[key,row.querySelector('.major-'+key).value.trim()])));const result=await post(endpoint('calculations'),{operation:'calculate_major_hazard',unit_name:$('#major-unit-name').value.trim(),unit_source_file:$('#major-unit-source').value.trim(),unit_source_locator:$('#major-unit-locator').value.trim(),materials});fillCalculationForm(result.item);$('#major-result').textContent='已计算 S = '+result.calculation.indicator+'。'+result.calculation.statement+'。记录已保存为“待复核”；请核对单元、物质适用性、临界量来源和最大存在量口径，再由专业人员填写复核信息并决定是否通过。';$('#major-result').classList.remove('hidden');await loadCalculations();}catch(error){notify(error.message);}finally{button.disabled=false;}};

// Each calculator creates a draft record; the reviewer must confirm inputs and rule applicability.
function calculatorField(label, placeholder='') {const wrapper=el('label',label);const input=el('input');input.placeholder=placeholder;input.setAttribute('aria-label',label);wrapper.append(input);return {wrapper,input};}
function sourcedControls(title, unit){const box=el('div',undefined,'calculator-source');const value=calculatorField(title+'（'+unit+'）','输入数值');const source=calculatorField(title+'来源文件','文件或标准名称');const locator=calculatorField(title+'来源位置','页码、表号或条款');box.append(value.wrapper,source.wrapper,locator.wrapper);return {box,read:()=>({value:value.input.value.trim(),source_file:source.input.value.trim(),source_locator:locator.input.value.trim()})};}
function createCalculator(title, note, build){const details=el('details',undefined,'extra-tools calculator');details.append(el('summary',title),el('p',note,'muted'));build(details);$('#major-hazard-calculator').after(details);}
function showCalculationResult(details, result){let message=details.querySelector('.calculator-result');if(!message){message=el('div',undefined,'inline-notice calculator-result');message.setAttribute('role','status');details.append(message);}message.textContent='计算结果：'+result.calculation.result+' '+result.calculation.result_unit+'。已保存为待复核记录；请核验依据、输入和适用条件。';fillCalculationForm(result.item);loadCalculations();}
createCalculator('计算消防用水量（单个火灾场景）','输入同一建筑、同一场景中经确认同时作用的各系统流量和持续时间。系统不自动选择适用系统或确定消防水池最终容积。',details=>{
 const name=calculatorField('建筑或火灾场景名称');details.append(name.wrapper);const list=el('div',undefined,'calculator-systems');details.append(list);
 function addRow(){const row=el('div',undefined,'calculator-system');const system=calculatorField('消防系统名称','例如室外消火栓');const flow=sourcedControls('设计流量','L/s');const duration=sourcedControls('火灾持续时间','h');row.append(system.wrapper,flow.box,duration.box,button('移除此系统',()=>row.remove()));row.read=()=>({name:system.input.value.trim(),flow:flow.read(),duration:duration.read()});list.append(row);}
 addRow();details.append(button('＋ 添加同时作用的系统',addRow));details.append(button('计算并保存待复核',async()=>{const result=await post(endpoint('calculations'),{operation:'calculate_fire_water',name:name.input.value.trim(),systems:[...list.children].map(row=>row.read())});showCalculationResult(details,result);},'primary'));
});
createCalculator('计算厂房泄压面积','仅适用于专业人员确认可采用 A = 10CV^(2/3) 的厂房计算段。容积、泄压比和长径比分段等条件应先核对。',details=>{
 const name=calculatorField('厂房或计算段名称');const volume=sourcedControls('厂房计算段容积 V','m³');const coefficient=sourcedControls('泄压比 C','m²/m³');details.append(name.wrapper,volume.box,coefficient.box);details.append(button('计算并保存待复核',async()=>{const result=await post(endpoint('calculations'),{operation:'calculate_pressure_relief',name:name.input.value.trim(),volume:volume.read(),coefficient:coefficient.read()});showCalculationResult(details,result);},'primary'));
});

createCalculator('距离差值辅助计算','仅比较人工确认的两个距离，不自动选择防火间距条款，也不判断合规。请核验对象、测量方式、适用条件及依据版本。',details=>{
 const name=calculatorField('比较对象');const actual=sourcedControls('实测或图示距离','m');const reference=sourcedControls('人工选定的参考距离','m');details.append(name.wrapper,actual.box,reference.box);details.append(button('计算差值并保存待复核',async()=>{const result=await post(endpoint('calculations'),{operation:'compare_distance',name:name.input.value.trim(),actual:actual.read(),reference:reference.read()});showCalculationResult(details,result);},'primary'));
});

// Keep unsaved project-specific ledger inputs from leaking into another project.
const dirtyLedgers=new Set();
for(const [selector,key] of [['#measures-card','measures'],['#calculations-card','calculations']]){
 const panel=$(selector);for(const event of ['input','change'])panel.addEventListener(event,()=>dirtyLedgers.add(key));
}
const selectProjectWithLedgerGuard=selectProject;
selectProject=async function(id){
 const old=selected;if(id!==old&&dirtyLedgers.size&&!confirm('安全措施或计算表单尚未保存，切换项目将清空表单。是否继续？'))return;
 await selectProjectWithLedgerGuard(id);
 if(selected!==old){clearMeasureForm();clearCalculationForm();document.querySelectorAll('#major-hazard-calculator input, .calculator input').forEach(input=>input.value='');document.querySelectorAll('.calculator-result').forEach(node=>node.remove());$('#major-result').classList.add('hidden');dirtyLedgers.clear();}
};

// Report-specific professional records are manually reviewed, versioned project evidence.
const professionalPanel=el('section',undefined,'card');
professionalPanel.id='professional-card';
professionalPanel.innerHTML=`<div class="card-heading"><div><span class="section-number">专业</span><h2>专业工作记录</h2></div></div>
<p class="section-description">按当前报告类型记录专业分析、核查或应急准备。请填写来源位置并由专业人员复核；只有复核通过的记录参与对应章节编写。类别是工作提示，是否适用由专业人员判断。</p>
<div class="settings-grid"><label>工作类别<select id="pro-kind"></select></label><label>标题<input id="pro-title" maxlength="200"></label></div>
<label>工作内容、过程及结论<textarea id="pro-content" rows="4" maxlength="8000" placeholder="写明对象、过程、适用条件、结果及尚待核实事项"></textarea></label><div id="pro-detail-fields" class="settings-grid"></div>
<div class="settings-grid"><label>来源文件<input id="pro-source_file" maxlength="300"></label><label>页码、段落、图号或记录位置<input id="pro-source_locator" maxlength="300"></label><label>对应主章节编号<input id="pro-report_section" maxlength="20" placeholder="例如 4"></label><label>复核状态<select id="pro-status"><option value="draft">待复核</option><option value="reviewed">专业复核通过</option><option value="rejected">复核不通过</option></select></label><label>专业复核人<input id="pro-reviewer" maxlength="120"></label></div>
<label>复核说明<textarea id="pro-review_note" rows="2" maxlength="2000"></textarea></label><div class="card-actions"><p id="pro-editing" class="muted">新建记录会保留来源及历史修订，复核状态由专业人员决定。</p><div><button type="button" id="pro-clear" class="secondary">清空</button> <button type="button" id="pro-save" class="primary">保存记录</button></div></div><div id="pro-list"></div>`;
$('#measures-card').before(professionalPanel);
let professionalId='', professionalDirty=false, professionalKinds={}, professionalSchemas={}, professionalDetailsByKind={}, previousProfessionalKind='';
const professionalFields=['kind','title','content','source_file','source_locator','report_section','status','reviewer','review_note'];
function renderProfessionalFields(values={}){const container=$('#pro-detail-fields');container.replaceChildren();for(const field of professionalSchemas[$('#pro-kind').value]||[]){const label=el('label',field.label+(field.required?'（复核必填）':''));const input=el(field.options?'select':'textarea');input.className='pro-detail';input.dataset.key=field.key;input.setAttribute('aria-label',field.label);if(field.options){const empty=el('option','请选择');empty.value='';input.append(empty);for(const choice of field.options){const option=el('option',choice);option.value=choice;input.append(option);}}else{input.rows=2;input.maxLength=2000;}input.value=values[field.key]||'';label.append(input);container.append(label);}}
function clearProfessional(){professionalId='';professionalDirty=false;professionalDetailsByKind={};previousProfessionalKind=$('#pro-kind').value;for(const key of professionalFields)if(!['kind','status'].includes(key))$('#pro-'+key).value='';$('#pro-status').value='draft';$('#pro-editing').textContent='新建记录会保留来源及历史修订，复核状态由专业人员决定。';if($('#pro-kind').value)$('#pro-report_section').value=professionalKinds[$('#pro-kind').value]?.[1]||'';renderProfessionalFields();}
professionalPanel.addEventListener('input',()=>professionalDirty=true);
professionalPanel.addEventListener('change',()=>professionalDirty=true);
$('#pro-kind').onchange=()=>{if(previousProfessionalKind)professionalDetailsByKind[previousProfessionalKind]=Object.fromEntries([...$('#pro-detail-fields').querySelectorAll('.pro-detail')].map(field=>[field.dataset.key,field.value]));previousProfessionalKind=$('#pro-kind').value;$('#pro-report_section').value=professionalKinds[previousProfessionalKind]?.[1]||'';renderProfessionalFields(professionalDetailsByKind[previousProfessionalKind]||{});};
async function loadProfessional(){if(!selected)return;try{const data=await api(endpoint('professional'));professionalKinds=data.kinds;professionalSchemas=data.schemas||{};const kind=$('#pro-kind');const chosen=kind.value;kind.replaceChildren();for(const [id,[label]] of Object.entries(data.kinds)){const option=el('option',label);option.value=id;kind.append(option);}if(data.kinds[chosen])kind.value=chosen;if(!professionalId&&!professionalDirty){previousProfessionalKind=kind.value;renderProfessionalFields(professionalDetailsByKind[kind.value]||{});}if(!professionalId&&!professionalDirty)$('#pro-report_section').value=data.kinds[kind.value]?.[1]||'';const list=$('#pro-list');list.replaceChildren();if(!data.items.length)list.append(el('p','尚无专业记录，请按项目实际情况添加并复核。','empty-small'));for(const item of data.items){const card=el('article',undefined,'evidence-item');card.append(el('strong','['+({draft:'待复核',reviewed:'复核通过',rejected:'复核不通过'}[item.status]||item.status)+'] '+(data.kinds[item.kind]?.[0]||item.kind)+' · '+item.title),el('p','来源：'+item.source_file+' · '+item.source_locator),el('small','章节 '+item.report_section+' · 复核人：'+(item.reviewer||'未填写')+' · 修订 v'+item.revision));card.append(button('编辑',()=>{professionalId=item.id;for(const key of professionalFields)$('#pro-'+key).value=item[key]||'';professionalDetailsByKind={[item.kind]:item.details||{}};previousProfessionalKind=item.kind;renderProfessionalFields(item.details||{});professionalDirty=false;$('#pro-editing').textContent='正在编辑修订 v'+item.revision+'，保存后保留历史版本。';professionalPanel.scrollIntoView({behavior:'smooth',block:'start'});}));list.append(card);}}catch(error){notify(error.message);}}
$('#pro-clear').onclick=clearProfessional;
$('#pro-save').onclick=async()=>{try{const payload=Object.fromEntries(professionalFields.map(key=>[key,$('#pro-'+key).value.trim()]));payload.details=Object.fromEntries([...$('#pro-detail-fields').querySelectorAll('.pro-detail')].map(field=>[field.dataset.key,field.value.trim()]));if(professionalId)payload.id=professionalId;const saved=await post(endpoint('professional'),payload);clearProfessional();await loadProfessional();await refresh();notify(payload.status==='reviewed'&&saved.item.status==='draft'?'记录内容有修改，已退回待复核；请核对后再次确认。':'专业记录已保存，请按需更新对应章节');}catch(error){notify(error.message);}};
const selectProjectWithProfessional=selectProject;
selectProject=async function(id){const old=selected;if(id!==old&&professionalDirty&&!confirm('专业工作记录尚未保存，切换项目将清空表单，是否继续？'))return;await selectProjectWithProfessional(id);if(selected!==old){clearProfessional();await loadProfessional();}};
window.addEventListener('beforeunload',e=>{if(professionalDirty){e.preventDefault();e.returnValue='';}});

// Local separated corpora and human-labelled retrieval checks.
const ragPanel=el('section',undefined,'card');ragPanel.id='rag-workbench';
ragPanel.innerHTML=`<div class="card-heading"><h2>检索评测</h2></div>
<p class="section-description">公司项目库仅检索当前项目资料；公共知识库仅检索已审核且符合有效期条件的条目。当前为本地原型，尚无多人账号和项目权限控制。此处用于检索测评，不生成回答；请在上方使用知识问答。</p>
<div class="settings-grid"><label>检索范围<select id="rag-scope"><option value="project">公司项目库 · 当前项目</option><option value="public">公共专业知识库</option></select></label><label>评测返回数量 K（1–20）<input id="rag-k" type="number" min="1" max="20" value="5"></label></div>
<label>检索问题<textarea id="rag-query" rows="2" placeholder="例如：项目涉及哪些危险化学品？"></textarea></label>
<div class="card-actions"><button type="button" id="rag-search" class="secondary">检索候选（最多 20 条）</button></div><p class="muted">勾选人工确认的相关证据，可更换问题继续寻找漏掉的相关证据；也可以在下方手工填写证据 ID。最后将问题改回要评测的问题，再计算指标。</p><div id="rag-results"></div>
<label>人工标注的相关证据 ID（每行一个）<textarea id="rag-labels" rows="4" placeholder="先检索并勾选相关证据；可以继续检索其他问题补充漏掉的证据"></textarea></label>
<div class="card-actions"><button type="button" id="rag-clear" class="secondary">清空标注</button><button type="button" id="rag-evaluate" class="primary">计算当前问题的指标</button></div><div id="rag-metrics" class="inline-notice hidden"></div><div class="card-actions"><button type="button" id="rag-add-case" class="secondary">保存本题到本次评测</button><button type="button" id="rag-export" class="secondary">下载本次评测 JSON</button></div><p id="rag-case-summary" class="muted">尚未保存测试题；页面关闭后未下载的结果不会保留。</p><p class="muted">Precision@K = 命中标注数 ÷ K；Recall@K = 命中标注数 ÷ 全部已标注相关证据数。标注不完整会使结果失真；本功能测检索，不等于报告事实正确率。</p>`;
$('#view-knowledge').prepend(ragPanel);
let ragProject='', ragLastEvaluation=null, ragCases=[];
function clearRagLabels(){ragLastEvaluation=null;$('#rag-labels').value='';$('#rag-results').replaceChildren();$('#rag-metrics').classList.add('hidden');}
$('#rag-scope').onchange=clearRagLabels;
$('#rag-clear').onclick=clearRagLabels;
function ragLabels(){return [...new Set($('#rag-labels').value.split(/\s+/).map(x=>x.trim()).filter(Boolean))];}
function renderRagResults(data){const box=$('#rag-results');box.replaceChildren();box.append(el('p','检索方式：'+({hybrid_qdrant_rrf:'关键词 + 本地向量 + 融合排序',keyword_fallback:'关键词回退',spreadsheet:'工作表单元格精确定位',empty:'知识库为空'}[data.retrieval_mode]||data.retrieval_mode)+(data.warning?'；'+data.warning:''),'muted'));if(!data.results.length)box.append(el('p','没有检索到内容。','empty-small'));for(const item of data.results){const label=el('label',undefined,'evidence-item');const check=el('input');check.type='checkbox';check.checked=ragLabels().includes(item.id);check.onchange=()=>{const ids=new Set(ragLabels());if(check.checked)ids.add(item.id);else ids.delete(item.id);$('#rag-labels').value=[...ids].join('\n');};label.append(check,el('strong',' '+item.source+' · '+item.locator),el('small','证据 ID：'+item.id),el('p',item.text));box.append(label);}}
async function runRag(operation){if(!selected)throw Error('请先选择项目');if(ragProject!==selected){clearRagLabels();ragProject=selected;}const query=$('#rag-query').value.trim();const k=Number($('#rag-k').value);const payload={operation,scope:$('#rag-scope').value,query,limit:operation==='search'?20:k};if(operation==='evaluate')payload.relevant_ids=ragLabels();const data=await post(endpoint('rag-test'),payload);renderRagResults(data);const display=$('#rag-metrics');display.classList.toggle('hidden',!data.metrics);if(data.metrics){const m=data.metrics;ragLastEvaluation={query,scope:payload.scope,k,relevant_ids:payload.relevant_ids,metrics:m,retrieval_mode:data.retrieval_mode,project_id:selected,evaluated_at:new Date().toISOString()};display.textContent=`Precision@${k} ${(m.precision_at_k*100).toFixed(1)}% · Recall@${k} ${(m.recall_at_k*100).toFixed(1)}% · 命中 ${m.hit_count}/${m.relevant_count} 个已标注证据 · 返回 ${m.returned_count} 条。未命中 ID：${m.unretrieved_relevant_ids.join('、')||'无'}。`;}}
$('#rag-search').onclick=()=>runRag('search').catch(e=>notify(e.message));
$('#rag-evaluate').onclick=()=>runRag('evaluate').catch(e=>notify(e.message));
function showRagCaseSummary(){const scope=$('#rag-scope').value;const k=Number($('#rag-k').value);const cases=ragCases.filter(x=>x.scope===scope&&x.k===k);const avg=key=>cases.reduce((sum,x)=>sum+x.metrics[key],0)/cases.length;$('#rag-case-summary').textContent=cases.length?`当前范围已保存 ${cases.length} 题；宏平均 Precision@K ${(avg('precision_at_k')*100).toFixed(1)}%，Recall@K ${(avg('recall_at_k')*100).toFixed(1)}%。仅供人工标注完整的测试集参考。`:'尚未保存测试题；页面关闭后未下载的结果不会保留。';}
$('#rag-add-case').onclick=()=>{if(!ragLastEvaluation){notify('请先计算当前问题的指标');return;}const c=ragLastEvaluation;const index=ragCases.findIndex(x=>x.scope===c.scope&&x.query===c.query&&x.k===c.k);if(index<0)ragCases.push(c);else ragCases[index]=c;showRagCaseSummary();notify('已保存本题到本次评测');};
$('#rag-export').onclick=()=>{if(!ragCases.length){notify('请先保存至少一道测试题');return;}const blob=new Blob([JSON.stringify({format_version:1,project_id:selected,cases:ragCases},null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);const a=el('a');a.href=url;a.download='rag-evaluation.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
$('#rag-scope').onchange=()=>{clearRagLabels();showRagCaseSummary();};$('#rag-k').onchange=showRagCaseSummary;
const selectProjectWithRag=selectProject;
selectProject=async function(id){const old=selected;await selectProjectWithRag(id);if(old!==selected){clearRagLabels();ragCases=[];ragProject=selected;showRagCaseSummary();}};

const publicImport=el('section',undefined,'card');
publicImport.innerHTML=`<div class="card-heading"><h2>导入公共资料</h2></div><p class="section-description">仅导入有权使用的公开法规、标准和专业资料。文本会拆分为待审核条目，确认来源、版本和适用范围后逐条审核；法规还需人工核验现行状态。不要在这里上传公司私密项目文件。单文件最多 20 MB、100 个文本块；扫描件需先 OCR。</p><div class="settings-grid"><label>知识分类<select id="public-import-category"><option value="regulation">法律法规与标准</option><option value="chemical">危险物料</option><option value="hazard">危险有害因素</option><option value="analysis_rule">分析规则与计算方法</option><option value="safety_measure">安全措施</option><option value="report_rule">报告编制规则</option><option value="case">历史案例</option></select></label><label>选择公开资料<input id="public-import-file" type="file" accept=".docx,.pdf,.txt,.md,.csv"></label></div><button type="button" id="public-import-submit" class="primary">导入为待审核条目</button><div id="public-import-result" class="inline-notice hidden"></div>`;
$('#view-knowledge').prepend(publicImport);
$('#public-import-submit').onclick=async()=>{const control=$('#public-import-submit');try{const file=$('#public-import-file').files[0];if(!file)throw Error('请先选择公开资料');control.disabled=true;const data=await api('/api/knowledge/import?filename='+encodeURIComponent(file.name)+'&category='+encodeURIComponent($('#public-import-category').value),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});const result=$('#public-import-result');result.textContent=data.duplicate?'知识库已存在相同文件或正文，已跳过重复导入。'+(data.existing_title?'现有条目：'+data.existing_title:''):'已导入 '+data.count+' 条待审核内容。'+(data.skipped?'已跳过 '+data.skipped+' 条现有内容。':'')+(data.warnings.length?'解析提示：'+data.warnings.join('；'):'请核对来源和适用范围后审核。');result.classList.remove('hidden');$('#public-import-file').value='';await loadKnowledge();}catch(error){notify(error.message);}finally{control.disabled=false;}};

// Official public-source research: generic queries only; no project file upload to search services.
const publicResearchPanel=el('section',undefined,'card');
publicResearchPanel.id='public-research';
publicResearchPanel.innerHTML=`<div class="card-heading"><div><span class="section-number">联网</span><h2>公共资料发现与更新</h2></div><span class="tag">官方来源 · 无需写作模型</span></div>
<p class="section-description">不知道该准备哪些依据？先按项目推荐，再勾选需要查找的主题。也可检查库内法规的修订、替代和废止线索。搜索仅发送下方公共检索词，不发送项目文件；结果需核对，不能自动认定现行有效。</p>
<div class="research-toolbar"><button id="research-recommend" class="secondary">按项目推荐资料</button><button id="research-library" class="secondary">检查库内法规更新</button></div>
<div id="research-topics" class="research-topics"></div><label>补充检索词<input id="research-query" maxlength="180" placeholder="例如：山东省 安全生产条例；不填写公司内部信息"></label>
<div class="card-actions"><span class="muted">每次最多 6 个主题；网页保存正文，PDF/DOCX 保存原文件。</span><button id="research-start" class="primary">搜索所选主题</button></div>
<h3 id="research-results-heading">检查与搜索结果</h3><p id="research-status" role="status" aria-live="polite"></p><p id="research-result-scope" class="muted"></p><div id="research-results"></div>`;
publicImport.after(publicResearchPanel);
let researchTimer=null;
function renderResearchState(state){
 $('#research-status').textContent=state.message||'请选择推荐主题或填写公共检索词。';
 $('#research-start').disabled=state.status==='running';
 $('#research-library').disabled=state.status==='running';
 $('#research-result-scope').textContent=(state.queries||[]).length?'本次检索：'+state.queries.join('；')+(state.checked_at?' · '+new Date(state.checked_at).toLocaleString('zh-CN'):''):'';
 const area=$('#research-results');area.replaceChildren();
 for(const item of state.candidates||[]){
  const card=el('article',undefined,'research-result');
  const title=el('a',item.title);title.href=item.url;title.target='_blank';title.rel='noopener noreferrer';
  card.append(title,el('p',item.summary,'muted'),el('p',item.notice,'muted'));
  const source=el('a',item.url,'research-source');source.href=item.url;source.target='_blank';source.rel='noopener noreferrer';source.title='在新标签页打开政府官网';card.append(source);
  const actions=el('div',undefined,'research-toolbar');
  const download=button('下载资料',async()=>{
   download.disabled=true;download.textContent='正在下载…';
   try{const response=await fetch('/api/knowledge/research/'+item.id+'/file');if(!response.ok){const error=await response.json();throw Error(error.error||'下载失败');}
    const blob=await response.blob();const url=URL.createObjectURL(blob);const link=el('a');link.href=url;
    const name=(response.headers.get('Content-Disposition')||'').split("filename*=UTF-8''")[1];link.download=name?decodeURIComponent(name):'公共资料';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
   }finally{download.disabled=false;download.textContent='下载资料';}
  },'secondary');
  const importControl=button('导入公共库待审核',async()=>{
   importControl.disabled=true;importControl.textContent='正在获取并导入…';
   try{const result=await post('/api/knowledge/research/'+item.id+'/import',{});
    notify(result.already_imported||result.duplicate?'这份资料已在知识库中，未重复添加':'已导入 '+result.count+' 条待审核内容，原有条目保留。'+(result.warnings||[]).join('；'));
    await loadKnowledge();
   }finally{importControl.disabled=false;importControl.textContent='导入公共库待审核';}
  },'secondary');actions.append(download,importControl);card.append(actions);area.append(card);
 }
 for(const error of state.errors||[])area.append(el('p',error.query+'：检索未完成，'+error.message,'muted'));
 if(state.status==='running')researchTimer=setTimeout(refreshPublicResearch,1800);
}
async function refreshPublicResearch(){clearTimeout(researchTimer);try{renderResearchState(await api('/api/knowledge/research'));}catch(error){$('#research-status').textContent=error.message;$('#research-start').disabled=false;$('#research-library').disabled=false;}}
async function chooseResearchTopics(kind){
 const data=await api('/api/knowledge/recommendations'+(selected?'?project_id='+encodeURIComponent(selected):''));
 const topics=data[kind]||[];const autoCheck=kind==='library'&&topics.length>0&&topics.length<=6;
 const area=$('#research-topics');area.replaceChildren();
 for(const topic of topics){const label=el('label',undefined,'research-topic');const box=el('input');box.type='checkbox';box.value=topic.query;box.checked=autoCheck;label.append(box,el('strong',topic.title),el('span',topic.reason,'muted'));area.append(label);}
 $('#research-status').textContent=(data[kind]||[]).length?data.notice+' 请勾选本次查询主题（最多 6 个）。':kind==='library'?'公共库尚无法规条目，可先使用“按项目推荐资料”。':'未找到可推荐主题，请填写检索词。';
 if(autoCheck)await startPublicResearch(topics.map(topic=>topic.query));
 else if(kind==='library'&&topics.length>6)$('#research-status').textContent='库内共有 '+topics.length+' 项法规，请勾选最多 6 项，再点击“搜索所选主题”。结果将在这里显示。';
}
async function startPublicResearch(queries){
 if(!queries.length||queries.length>6)throw Error('请选择 1—6 个主题（含补充检索词）');
 clearTimeout(researchTimer);
 $('#research-start').disabled=true;$('#research-library').disabled=true;
 $('#research-status').textContent='正在启动检查，请稍候…';
 try{renderResearchState(await post('/api/knowledge/research',{queries}));$('#research-results-heading').scrollIntoView({behavior:'smooth',block:'start'});}
 catch(error){$('#research-start').disabled=false;$('#research-library').disabled=false;$('#research-status').textContent='检查未启动：'+error.message;throw error;}
}
$('#research-recommend').onclick=()=>chooseResearchTopics('topics').catch(error=>notify(error.message));
$('#research-library').onclick=()=>chooseResearchTopics('library').catch(error=>notify(error.message));
$('#research-start').onclick=async()=>{try{const queries=[...$('#research-topics').querySelectorAll('input:checked')].map(x=>x.value);const custom=$('#research-query').value.trim();if(custom)queries.push(custom);await startPublicResearch(queries);}catch(error){notify(error.message);}};
const loadKnowledgeBeforePublicResearch=loadKnowledge;
loadKnowledge=async function(){await loadKnowledgeBeforePublicResearch();await refreshPublicResearch();};



// Evidence-grounded knowledge questions, distinct from retrieval evaluation.
const qaPanel=el('section',undefined,'card');qaPanel.id='knowledge-qa';
qaPanel.innerHTML=`<div class="qa-heading"><span class="qa-icon" aria-hidden="true">✦</span><div><span class="qa-kicker">KNOWLEDGE ASSISTANT</span><h2>知识问答</h2><p>提出问题，获取结合资料整理的回答。</p></div></div><p class="section-description">依据已审核资料回答；有效性未核验的条文仅供阅读解释，并明确提示。回答后可展开查看来源。</p><div class="settings-grid"><label>知识范围<select id="qa-scope"><option value="public">公共专业知识库</option><option value="project">公司项目库 · 当前项目</option></select></label><label>回答模型<select id="qa-model"></select></label></div><p id="qa-provider" class="muted"></p><label>问题<textarea id="qa-question" rows="3" maxlength="500" placeholder="例如：资料中列出了哪些重大事故隐患情形？"></textarea></label><div class="card-actions"><button type="button" id="qa-ask" class="primary">检索并回答</button><button type="button" id="qa-stop" class="secondary hidden">停止回答</button></div><div id="qa-result" aria-live="polite"></div>`;
$('#view-knowledge').prepend(qaPanel);
let qaSignature='';
function syncQaModels(){const items=(modelSettings?.models||[]).filter(m=>m.private_qa);const sig=JSON.stringify(items.map(m=>[m.id,m.name,m.model,m.base_url]));if(sig!==qaSignature){const select=$('#qa-model'),old=select.value;select.replaceChildren();if(!items.length){const option=el('option','请先配置模型');option.value='';select.append(option);}for(const m of items){const option=el('option',m.name+' · '+m.model);option.value=m.id;select.append(option);}if(items.some(m=>m.id===old))select.value=old;else if(items.some(m=>m.id===selectedModel()))select.value=selectedModel();qaSignature=sig;}const m=items.find(x=>x.id===$('#qa-model').value);let host='未配置';try{if(m)host=new URL(m.base_url).host;}catch{}$('#qa-provider').textContent='模型服务：'+host+'。提问和检索到的片段将发送至该服务；本机模型也需确认地址。';}
function showQa(project){syncQaModels();const busy=project.busy&&project.current_operation==='knowledge-qa';$('#qa-ask').disabled=project.busy;$('#qa-stop').classList.toggle('hidden',!busy);$('#qa-stop').disabled=project.cancel_requested;const box=$('#qa-result');box.replaceChildren();if(busy){box.append(el('p',project.message,'muted'));return;}const result=project.qa_result;if(!result)return;box.append(el('div','✦  知识助手','qa-answer-label'),el('p',result.question,'qa-user-question'));const ids=new Map((result.sources||[]).map((x,i)=>[x.id,i+1]));for(const para of result.paragraphs||[])box.append(el('p',para.text+' '+para.evidence_ids.map(id=>'['+ids.get(id)+']').join(''),'qa-answer-paragraph'));for(const warning of result.validity_warnings||[])box.append(el('p',warning,'conflict'));if(result.missing?.length){box.append(el('strong','资料不足或待确认'));for(const item of result.missing)box.append(el('p','• '+item));}if(result.retrieval_exclusions?.length){const excluded=el('details');excluded.append(el('summary','已审核但未纳入检索的知识（显示 '+result.retrieval_exclusions.length+' 条，最多30条）'));for(const item of result.retrieval_exclusions)excluded.append(el('p',item.title+'：'+item.reason));box.append(excluded);}if(result.sources?.length){const details=el('details');details.append(el('summary','查看发送给模型的引用片段（'+result.sources.length+'）'));result.sources.forEach((src,i)=>{const item=el('article',undefined,'evidence-item');item.append(el('strong','['+(i+1)+'] '+src.source+' · '+src.locator),el('p',src.text||''));details.append(item);});box.append(details);}if(result.sent_evidence?.length){const sent=el('details');sent.append(el('summary','查看本次发送给模型的全部资料片段（'+result.sent_evidence.length+'）'));for(const src of result.sent_evidence){const item=el('article',undefined,'evidence-item');item.append(el('strong',src.source+' · '+src.locator),el('p',src.text));sent.append(item);}box.append(sent);}box.append(el('p','引用表示模型选择了对应资料，并不保证内容获得支持；请专业人员核对原文及版本。','muted'));}
const renderWithKnowledgeQa=render;render=function(project){renderWithKnowledgeQa(project);showQa(project);};
$('#qa-model').onchange=syncQaModels;
$('#qa-ask').onclick=async()=>{try{syncQaModels();const question=$('#qa-question').value.trim(),model=$('#qa-model').value,scope=$('#qa-scope').value;if(!question)throw Error('请填写问题');if(!model){openModelSettings();throw Error('请先配置并选择模型');}const m=modelSettings.models.find(x=>x.id===model);let host='所选模型服务';try{host=new URL(m.base_url).host;}catch{}if(!confirm('问题和检索到的'+(scope==='project'?'当前项目资料':'公共知识')+'片段将发送至 '+host+'。片段经本机切分和筛选，但仍可能包含姓名、电话或其他敏感信息，不保证自动脱敏；请确认资料适合发送。是否继续？'))return;await post(endpoint('knowledge-qa'),{question,scope,model_id:model});await refresh();}catch(e){notify(e.message);}};
$('#qa-stop').onclick=async()=>{try{await post(endpoint('cancel'));await refresh();}catch(e){notify(e.message);}};


// Task navigation and compact advanced knowledge tools.
const sidebarNav=el('nav',undefined,'task-navigation');sidebarNav.setAttribute('aria-label','功能导航');
const taskTitle=el('div','工作台','task-nav-title');sidebarNav.append(taskTitle);
const navGroups=[
 ['资料管理', [['资料导入','materials','#upload-title'],['基本信息','materials','#facts-card'],['图件与位置','materials','#asset-list']]],
 ['报告编制', [['编写与修订','draft','#view-draft'],['专业分析','materials','#professional-card'],['安全措施','materials','#measures-card'],['分析计算','materials','#calculations-card'],['历史版本','history','#view-history']]],
 ['知识中心', [['知识问答','knowledge','#knowledge-qa'],['知识维护','knowledge','#kb-category'],['检索评测','knowledge','#rag-advanced']]]
];
const taskButtons=[];
for(const [name,links] of navGroups){const group=el('div',undefined,'task-nav-group');group.append(el('div',name,'task-nav-heading'));for(const [label,target,anchor] of links){const b=button('',async()=>{if(!selected){notify('请先创建或选择项目');return;}const previousView=view;showView(target);if(target==='knowledge'&&previousView!=='knowledge')await loadKnowledge();let element=$(anchor);if(element?.classList.contains('hidden')&&anchor==='#measures-card'){notify('当前报告类型不使用安全措施承接台账，已跳转到分析计算');element=$('#calculations-card');}if(element){if(element.tagName==='DETAILS')element.open=true;const outer=element.closest('details');if(outer)outer.open=true;const section=element.closest('.card')||element;section.scrollIntoView({behavior:'smooth',block:'start'});}taskButtons.forEach(item=>item.classList.toggle('is-current',item===b));},'task-nav-link');b.append(el('span','·','task-nav-dot'),el('span',label));b.dataset.targetView=target;group.append(b);taskButtons.push(b);}sidebarNav.append(group);}
$('aside').insertBefore(sidebarNav,$('.aside-label'));
const showViewWithSidebar=showView;
showView=function(name){showViewWithSidebar(name);taskButtons.forEach(b=>b.classList.toggle('is-current',b.dataset.targetView===name && ((name==='knowledge'&&b.textContent.includes('知识问答'))||(name==='draft'&&b.textContent.includes('编写与修订'))||(name==='history'&&b.textContent.includes('历史版本'))||(name==='materials'&&b.textContent.includes('资料导入')))));};
const ragAdvanced=el('details',undefined,'card advanced-tools');ragAdvanced.id='rag-advanced';ragAdvanced.append(el('summary','高级工具：检索评测与调试'));ragPanel.before(ragAdvanced);ragAdvanced.append(ragPanel);ragPanel.classList.add('advanced-inner');
const kbSearch=$('#kb-query')?.closest('section');if(kbSearch){const searchDetails=el('details',undefined,'card advanced-tools');searchDetails.append(el('summary','高级工具：直接检索知识条目'));kbSearch.before(searchDetails);searchDetails.append(kbSearch);kbSearch.classList.add('advanced-inner');}
const figureSection=$('#asset-list').closest('section');figureSection.id='figure-card';const guide=el('div',undefined,'figure-guide');guide.append(el('strong','图片如何进入报告？'),el('p','① 上传图片或 PDF  ② 选择章节末尾或指定段落后，勾选“放入报告”，填写图题与页码并保存  ③ 重新生成报告，或在已有草稿中保存一次章节后下载 Word。'),el('small','如原段落被修改或删除，图件会暂放在文末并在核对清单提示，请重新选择位置。DWG/DXF 需先导出为 PDF 或图片。'));figureSection.querySelector('.section-description').after(guide);

// A chapter-oriented editor built on the existing save and generation handlers.
const editorRenderBeforeWorkspace=renderEditor;
renderEditor=function(){
  editorRenderBeforeWorkspace();
  if(!report)return;
  let layout=$('#chapter-workspace');
  if(!layout){
    layout=el('div',undefined,'chapter-workspace');layout.id='chapter-workspace';
    const nav=el('nav',undefined,'chapter-navigation');nav.setAttribute('aria-label','报告章节');nav.append(el('div','报告目录','workspace-column-title'));const list=el('div');list.id='chapter-navigation-list';nav.append(list);
    const paper=el('div',undefined,'chapter-paper');paper.append(el('div','REPORT EDITOR  /  章节正文','paper-kicker'));const title=el('h3');title.id='chapter-paper-title';paper.append(title);
    const assistant=el('div',undefined,'chapter-assistant');assistant.append(el('div','✦  编写助手','workspace-column-title'),el('p','填写修改要求后，可勾选小节局部改写，也可选择重写整章。','muted'));
    const anchor=$('#paragraph-editor');anchor.before(layout);layout.append(nav,paper,assistant);
    for(const id of ['chapter-generation-warning','paragraph-editor','table-editor']){const node=$('#'+id);if(node)paper.append(node);}
    for(const id of ['chapter-prompt-box','materials-advisor']){const node=$('#'+id);if(node)assistant.append(node);}
    const actions=el('div',undefined,'assistant-actions');actions.append(button('重写整章',()=>$('#rewrite-current').click(),'secondary'),button('检查所需资料',()=>$('#ask-materials').click(),'secondary'));assistant.append(actions);
    for(const node of [$('#chapter-review').closest('details'),$('#agent-trace-panel'),$('#chapter-source-review'),$('#chapter-grounded-review')])if(node)assistant.append(node);
  }
  let title=layout.querySelector('#chapter-paper-title');
  if(!title){
    title=el('h3');
    title.id='chapter-paper-title';
    layout.querySelector('.chapter-paper').prepend(title);
  }
  title.textContent=report.sections[currentChapter].title;
  const list=$('#chapter-navigation-list');list.replaceChildren();
  report.sections.forEach((section,index)=>{const item=button(section.title,()=>{if(index===currentChapter)return;$('#editor-chapter').value=String(index);$('#editor-chapter').dispatchEvent(new Event('change'));},'chapter-navigation-item');item.classList.toggle('active',index===currentChapter);item.setAttribute('aria-current',index===currentChapter?'true':'false');list.append(item);});
};

// Keep the generation setup available without hiding the report under a long form.
const generationCard=$('#view-draft > section.card');
const generationDisclosure=el('details',undefined,'card generation-disclosure');
generationDisclosure.append(el('summary','生成设置与章节范围'));generationCard.before(generationDisclosure);generationDisclosure.append(generationCard);
const renderBeforeGenerationDisclosure=render;
render=function(project){renderBeforeGenerationDisclosure(project);if(generationDisclosure.dataset.projectId!==project.id){generationDisclosure.dataset.projectId=project.id;generationDisclosure.open=!project.has_report;}};

// A report template is kept separate from factual project documents.
let templateCandidate=null;
function renderTemplateSettings(project){
 let panel=$('#report-template-settings');
 if(!panel){
  panel=el('details',undefined,'evidence-panel');panel.id='report-template-settings';
  panel.append(el('summary','报告模板 · 上传并确认目录与格式'));
  panel.append(el('p','上传 .docx 后先预览目录，可修改标题再确认应用。生成采用目录，Word 采用首个分节的纸张、页边距及正文/标题样式。复杂封面、多分节、页眉页脚和原表格布局暂不复刻；模板中的原项目内容不作为事实资料。','muted'));
  const state=el('p');state.id='report-template-state';panel.append(state);
  const input=el('input');input.type='file';input.accept='.docx';input.id='report-template-file';input.setAttribute('aria-label','选择报告模板 Word 文件');panel.append(input);
  const preview=el('div');preview.id='report-template-preview';preview.className='hidden';
  const note=el('p');note.id='report-template-note';preview.append(note);
  const outline=el('textarea');outline.id='report-template-outline';outline.rows=12;outline.setAttribute('aria-label','确认模板目录，每行一个标题');preview.append(outline);
  const apply=button('确认应用模板',async()=>{
   if(!templateCandidate)return;
   const headings=outline.value.split('\n').map(x=>x.trim()).filter(Boolean).map(text=>{const n=text.match(/^\d+(?:\.\d+)*/);return {text,level:n?n[0].split('.').length:0};});
   if(!confirm('应用该目录和格式？下一次生成将按新目录建立草稿，已有版本保留。请确认模板适用于当前报告类型。'))return;
   apply.disabled=true;try{await post(endpoint('template-apply'),{sha256:templateCandidate.sha256,headings});templateCandidate=null;preview.classList.add('hidden');input.value='';await refresh();buildChapterChecks();notify('模板已应用，请选择新目录中的章节生成');}finally{apply.disabled=!!current?.busy;}
  },'primary');apply.id='report-template-apply';preview.append(apply);panel.append(preview);
  input.onchange=async()=>{const file=input.files[0];if(!file)return;templateCandidate=null;preview.classList.add('hidden');input.disabled=true;try{const result=await api(endpoint('template-upload')+'?name='+encodeURIComponent(file.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});templateCandidate=result.candidate;outline.value=templateCandidate.headings.map(h=>h.text).join('\n');note.textContent='已识别 '+templateCandidate.headings.length+' 个标题。请核对并修正目录；格式只参考样式，不带入正文和原图。';preview.classList.remove('hidden');}catch(error){notify(error.message);}finally{input.disabled=!!current?.busy;}};
  const reset=button('恢复默认模板',async()=>{if(!confirm('恢复当前报告类型的默认目录和格式？已有报告版本保留。'))return;await post(endpoint('template-reset'),{});templateCandidate=null;preview.classList.add('hidden');await refresh();buildChapterChecks();});reset.id='report-template-reset';panel.append(reset);
  $('#dropzone').before(panel);
 }
 $('#report-template-state').textContent=project.report_template?'当前模板：'+project.report_template.name+' · '+project.report_template.headings.length+' 个标题':'当前采用系统默认模板';
 for(const id of ['report-template-file','report-template-apply','report-template-reset'])$('#'+id).disabled=!!project.busy;
 $('#report-template-reset').classList.toggle('hidden',!project.report_template);
 if(panel.dataset.projectId!==project.id){templateCandidate=null;$('#report-template-preview').classList.add('hidden');$('#report-template-file').value='';panel.dataset.projectId=project.id;}
}

let templateBodyData=null;
async function loadTemplateBody(){
 const requestedProject=selected;const data=await api(endpoint('report-template-content'));if(requestedProject!==selected)return;
 templateBodyData=data;let box=$('#template-body-panel');
 if(!box){box=el('details',undefined,'evidence-panel');box.id='template-body-panel';box.dataset.key=selected+':'+(current?.report_template?.sha256||'');$('#report-template-settings').append(box);}
 const oldFilter=box.querySelector('select')?.value||'';box.replaceChildren();box.open=true;
 box.append(el('summary','模板正文复用审核（'+data.blocks.length+' 段）'),el('p','默认仅参考，不进入生成。请逐段核对专业表述及适用性；可编辑为通用表述后批准原文复用。带厂名、参数、规范或结论的段落应结合项目改写，项目事实须另有资料支持。','muted'));
 if(!data.blocks.length){box.append(el('p','未提取到正文候选。旧模板请重新上传并应用；章节标题需使用 Word 标题样式。'));return;}
 const search=el('input');search.type='search';search.placeholder='查找模板段落，例如：触电、火灾';search.setAttribute('aria-label','搜索模板正文');
 const filter=el('select');filter.setAttribute('aria-label','按章节筛选模板段落');const all=el('option','全部章节');all.value='';filter.append(all);
 for(const heading of [...new Set(data.blocks.map(b=>b.heading))]){const opt=el('option',heading);opt.value=heading;filter.append(opt);}filter.value=oldFilter;
 const list=el('div');let page=0;const pager=el('div',undefined,'file-bulk-toolbar');const previous=button('上一页',()=>{page--;draw();list.scrollIntoView({behavior:'smooth',block:'start'});});const next=button('下一页',()=>{page++;draw();list.scrollIntoView({behavior:'smooth',block:'start'});});const count=el('span');pager.append(previous,count,next);box.append(filter,search,list,pager);
 function draw(){
  const blocks=data.blocks.filter(b=>(!filter.value||b.heading===filter.value)&&(!search.value.trim()||b.text.includes(search.value.trim())||b.heading.includes(search.value.trim())));const total=Math.max(1,Math.ceil(blocks.length/12));page=Math.max(0,Math.min(page,total-1));count.textContent=(page+1)+' / '+total+' 页 · '+blocks.length+' 段';previous.disabled=page===0;next.disabled=page+1>=total;list.replaceChildren();
  for(const b of blocks.slice(page*12,(page+1)*12)){
   const card=el('div',undefined,'template-body-card');card.append(el('strong',(b.source_file||'报告模板')+' · '+(b.source_heading||b.heading)+' · '+b.locator));
   const target=el('select');target.setAttribute('aria-label',b.id+'目标标题');target.append(new Option('请选择本报告的目标章节或小节',''));for(const h of data.headings)target.append(new Option(h.text,h.text));target.value=b.heading;card.append(target);
   const original=el('details');original.append(el('summary','查看模板原文'),el('p',b.original_text));card.append(original);
   const text=el('textarea');text.rows=5;text.value=b.text;text.maxLength=12000;text.setAttribute('aria-label',b.id+'复用正文');card.append(text);
   const mode=el('select');mode.setAttribute('aria-label',b.id+'复用方式');for(const [value,label] of [['reference','仅作参考（不进入生成）'],['direct','审核后原文复用'],['adapt','结合本项目改写'],['exclude','不使用']]){const opt=el('option',label);opt.value=value;opt.selected=b.decision===value;mode.append(opt);}card.append(mode);
   if(b.risks?.length)card.append(el('p','需核对：'+b.risks.join('、'),'conflict'));
   const applicability=el('textarea');applicability.rows=2;applicability.value=b.applicability||'';applicability.maxLength=1000;applicability.placeholder='适用对象、工况和条件，例如：本项目存在低压配电及用电设备，作为通用触电机理分析，不认定现场已存在缺陷。';applicability.setAttribute('aria-label',b.id+'适用条件');card.append(applicability);
   const label=el('label');const confirmed=el('input');confirmed.type='checkbox';label.append(confirmed,document.createTextNode(' 已核对专业准确性和当前项目适用条件'));card.append(label);
   card.append(el('small',b.reviewed?'已审核；修改后需再次勾选确认并保存':'尚未批准用于正文'));
   const save=button('保存本段复用设置',async()=>{save.disabled=true;try{await post(endpoint('template-content-review'),{id:b.id,expected_revision:data.content_revision,heading:target.value,text:text.value,decision:mode.value,applicability:applicability.value,applicability_confirmed:confirmed.checked});await loadTemplateBody();await refresh();notify('本段设置已保存；按需更新对应章节');}catch(error){save.disabled=false;throw error;}},'secondary');save.disabled=!!current?.busy;card.append(save);list.append(card);
  }
 }
 filter.onchange=()=>{page=0;draw();};search.oninput=()=>{page=0;draw();};draw();
}
const renderTemplateBeforeBody=renderTemplateSettings;
renderTemplateSettings=function(project){
 renderTemplateBeforeBody(project);let control=$('#manage-template-body');if(!control){control=button('审核参考正文与模板复用',()=>loadTemplateBody(),'secondary');control.id='manage-template-body';$('#report-template-settings').append(control);}
 control.disabled=!!project.busy||!(project.report_template||project.reference_reuse_count);
 const panel=$('#template-body-panel');const key=project.id+':'+(project.report_template?.sha256||'');if(panel&&panel.dataset.key!==key){panel.remove();templateBodyData=null;}if($('#template-body-panel'))$('#template-body-panel').dataset.key=key;
};

function renderChapterWorkflow(){
 if(!report?.sections?.[currentChapter])return;const title=$('#chapter-paper-title');if(!title)return;const section=report.sections[currentChapter],id=sectionId(section);const status=report.chapter_workflow?.[id]||{locked:false,status:'待确认',warnings:[]};
 let bar=$('#chapter-workflow-controls');if(!bar){bar=el('div',undefined,'chapter-workflow-controls');bar.id='chapter-workflow-controls';title.after(bar);}bar.replaceChildren();
 for(const [index,item] of [...($('#chapter-navigation-list')?.children||[])].entries()){const entry=report.sections[index];if(entry)item.textContent=entry.title+' · '+(report.chapter_workflow?.[sectionId(entry)]?.status||'待确认');}
 bar.append(el('strong',status.status));for(const warning of status.warnings||[])bar.append(el('p',warning,'conflict'));
 async function approve(locked){if(factsDirty)await saveFacts();if(editorDirty)await saveSection();await post(endpoint('chapter-approval'),{base_version:current.report_version,chapter_id:id,locked});loadedVersion=null;await refresh();}
 const lock=button(status.locked?'解锁编辑':'确认本章并锁定',()=>approve(!status.locked),'secondary');lock.disabled=!!current.busy;bar.append(lock);
 if(status.locked&&status.warnings?.length){const reconfirm=button('复核后重新确认',()=>approve(true),'secondary');reconfirm.disabled=!!current.busy;bar.append(reconfirm);}
 async function move(offset){if(editorDirty)await saveSection();const order=report.sections.map(sectionId);const index=order.indexOf(id),other=index+offset;if(other<0||other>=order.length)return;[order[index],order[other]]=[order[other],order[index]];await post(endpoint('chapter-order'),{base_version:current.report_version,order});currentChapter=other;loadedVersion=null;await refresh();}
 const up=button('↑ 上移',()=>move(-1),'secondary'),down=button('↓ 下移',()=>move(1),'secondary');up.disabled=current.busy||currentChapter===0;down.disabled=current.busy||currentChapter===report.sections.length-1;bar.append(up,down);
 bar.append(el('small','排序保留原章节编号；组稿前会检查编号顺序。'));
 for(const input of document.querySelectorAll('#paragraph-editor textarea,#paragraph-editor select,#paragraph-editor button,#table-editor textarea,#table-editor button'))input.disabled=!!current.busy||status.locked;
 for(const key of ['save-section','add-paragraph','rewrite-current']){const node=$('#'+key);if(node)node.disabled=!!current.busy||status.locked;}
 for(const box of $('#chapter-checks').querySelectorAll('input')){const locked=report.chapter_workflow?.[box.value]?.locked;box.disabled=!!current.busy||!!locked;if(locked)box.checked=false;}
}
const renderEditorBeforeWorkflow=renderEditor;
renderEditor=function(){renderEditorBeforeWorkflow();renderChapterWorkflow();};
async function inspectAssembly(){
 let box=$('#assembly-panel');if(!box){box=el('dialog');box.id='assembly-panel';box.setAttribute('aria-label','最终组稿检查');document.body.append(box);}
 if(box.open)return;
 if(box.dataset.checking==='true'||box.dataset.assembling==='true'){box.showModal();return;}
 box.dataset.checking='true';
 const close=button('关闭',()=>box.close()),heading=el('h2','最终组稿检查'),status=el('p','正在检查章节、来源、附件与确认状态，请稍候……');status.setAttribute('role','status');status.setAttribute('aria-live','polite');box.replaceChildren(heading,close,status);box.showModal();
 const control=$('#inspect-assembly');if(control)control.disabled=true;
 try{
  if(editorDirty)await saveSection();const data=await post(endpoint('assembly-check'),{base_version:current.report_version});
  status.textContent=data.can_assemble?'检查完成，可以组装总稿。':'检查完成：有 '+data.blockers.length+' 项需要处理，暂不能生成正式总稿。';box.append(el('p',data.note));
  for(const [title,items] of [['需先处理的问题',data.blockers],['待专业审核提示',data.warnings]]){const group=el('details');group.open=!!items.length;group.append(el('summary',title+'（'+items.length+'）'));const list=el('ul');for(const item of items)list.append(el('li',item));group.append(list);box.append(group);}
  const assemble=button('按当前顺序组装总稿',async()=>{
   if(data.warnings.length&&!confirm('已查看组稿提示，并确认保留待专业审核事项继续组稿？'))return;
   assemble.disabled=true;box.dataset.assembling='true';status.textContent='正在组装章节、附入原件并计算目录页码，请勿重复提交。关闭窗口后任务仍会继续，可重新打开查看进度。';
   try{const result=await post(endpoint('assemble'),{base_version:current.report_version,acknowledge_warnings:true});loadedVersion=null;status.textContent='总稿已保存为新版本，可下载；本次未调用模型。';const links=el('div',undefined,'assembly-downloads');links.append(download('report.docx','下载总稿 Word',result.version),download('review.html','查看核对清单',result.version));if(result.pdf_ready)links.append(download('report.pdf','下载分页 PDF',result.version));box.append(links);try{await refresh();}catch(refreshError){status.textContent='总稿已保存，可使用下方链接下载。页面刷新未完成：'+refreshError.message;}}
   catch(error){status.textContent='本次组装未完成：'+error.message+'。已有版本保留。';assemble.disabled=false;}
   finally{delete box.dataset.assembling;}
  },'primary');assemble.disabled=!data.can_assemble||current.busy;box.append(assemble);
 }catch(error){status.textContent='组稿检查未完成：'+error.message;box.append(button('重新检查',()=>{box.close();return inspectAssembly();}));}
 finally{delete box.dataset.checking;if(control)control.disabled=!!current.busy||!current.has_report;}
}
const renderBeforeAssembly=render;
render=function(project){renderBeforeAssembly(project);if(report)renderChapterWorkflow();let control=$('#inspect-assembly');if(!control){control=button('检查并组装总稿',inspectAssembly,'secondary');control.id='inspect-assembly';$('#editor-card .card-heading').append(control);}control.disabled=!!project.busy||!project.has_report;};
