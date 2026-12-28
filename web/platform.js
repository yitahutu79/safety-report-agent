/* Unified product navigation. Existing report editing and themes stay intact. */
(() => {
  'use strict';
  const q = (s) => document.querySelector(s);
  const proofs = new URLSearchParams(location.hash.startsWith('#setup?') ? location.hash.slice(7) : '');
  if (location.hash.startsWith('#setup?')) history.replaceState(null, '', location.pathname + location.search);
  const loginForm = q('#login-form');
  loginForm.querySelector('.eyebrow')?.remove();
  loginForm.querySelector('h1').textContent = '登录安设智编';
  loginForm.querySelector('p').textContent = '一个账号进入报告编制、知识中心与平台管理。';
  const realmLabel = document.createElement('label');
  realmLabel.innerHTML = '账号类型<select id="platform-realm"><option value="internal">企业内部账号</option><option value="commercial">订阅账号</option></select>';
  const usernameLabel = document.createElement('label');
  usernameLabel.innerHTML = '登录名<input id="platform-username" autocomplete="username">';
  loginForm.insertBefore(realmLabel, q('#password').closest('label'));
  loginForm.insertBefore(usernameLabel, q('#password').closest('label'));
  q('#password').closest('label').firstChild.textContent = '密码';
  const first = document.createElement('details');
  first.innerHTML = '<summary>管理员或受邀成员凭证登录</summary><p>使用对应账号类型的初始化凭证进入，再在账号设置中建立登录名和密码。</p><label>初始化凭证<input id="platform-credential" type="password" autocomplete="off"></label><button type="button" id="platform-connect" class="secondary">首次连接</button>';
  loginForm.append(first);
  const nav = document.createElement('nav');
  nav.className = 'platform-navigation';
  nav.setAttribute('aria-label', '平台功能');
  const items = [
    ['report','报告编制','file-text'], ['files','资料与知识中心','library-big'],
    ['knowledge','法规更新','book-open'], ['qa','知识问答','search'],
    ['users','账号与权限','shield-check'], ['billing','套餐与订阅','sliders-horizontal'],
    ['settings','账号设置','sliders-horizontal'],
    ['jobs','任务中心','clock-3'], ['security','安全与隔离中心','shield-check'], ['evaluation','检索评测','search'],
    ['audit','审计记录','file-text'], ['overview','运行概况','layout-dashboard'],
    ['messages','公告与留言','circle-check'],
  ];
  const actions=document.createElement('div');actions.className='platform-center-actions';
  for (const [index,[page,text,icon]] of items.entries()) {
    const button = document.createElement('button');
    button.type='button';button.dataset.platformPage=page;
    const image=document.createElement('img');image.src='/ui-icons/'+icon+'.svg';image.alt='';
    button.append(image,document.createTextNode(text));
    button.title=text;
    button.setAttribute('aria-label',text);
    button.onclick=()=>{
      openPage(page);
      if (page==='report' && me?.report_access) {
        const rail=q('#workbench-sidebar');
        const start=selected ? sidebarNav : q('#new-project');
        rail.scrollTop += start.getBoundingClientRect().top - rail.getBoundingClientRect().top - 12;
      }
    };
    (index < 9 ? nav : actions).append(button);
  }
  q('#open-models').before(nav);
  sidebarNav.classList.add('platform-project-controls');
  recycleButton.classList.add('platform-project-controls');
  const panel = document.createElement('section');
  panel.id='platform-library';panel.hidden=true;
  const heading=document.createElement('div');heading.className='platform-center-heading';
  const title=document.createElement('h1');title.textContent='资料与知识中心';
  const intro=document.createElement('p');intro.textContent='知识经审核并按账号授权后，可由报告编写自动检索使用；本项目原始资料仍在报告编制中管理。';
  heading.append(title,intro);
  const isolation = document.createElement('details');
  isolation.className = 'platform-isolation';
  isolation.hidden = true;
  const isolationHeading = document.createElement('summary');
  isolationHeading.textContent = '资料库隔离状态';
  const isolationStatus = document.createElement('div');
  isolationStatus.setAttribute('aria-live', 'polite');
  isolation.append(isolationHeading, isolationStatus);
  const frame=document.createElement('iframe');frame.title='资料与知识中心工作区';frame.id='platform-library-frame';
  panel.append(heading,actions,isolation,frame);q('.shell>main').append(panel);
  const account=document.createElement('div');account.className='platform-account';
  const accountName=document.createElement('span');
  const signout=document.createElement('button');signout.type='button';signout.textContent='退出登录';
  signout.onclick=async()=>{if(!confirm('退出当前账号？请先保存正在编辑的报告。'))return;await fetch('/api/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});location.reload();};
  account.append(accountName,signout);q('.header-tags').append(account);
  let me=null,activePage=location.hash==='#email-settings'?'settings':'report';
  // Keep the report and the knowledge iframe mounted while viewing plans.
  function showSubscription(reason) {
    const dialog = document.createElement('dialog');
    dialog.className = 'platform-subscription';
    dialog.setAttribute('aria-labelledby', 'subscription-title');
    const title = document.createElement('h2');
    title.id = 'subscription-title';
    title.textContent = reason;
    const hint = document.createElement('p');
    hint.textContent = '关闭后可继续编辑、预览和检索。开通后请重新执行刚才的操作。';
    const back = document.createElement('button');
    back.type = 'button';
    back.className = 'secondary';
    back.textContent = '返回工作台';
    back.onclick = () => dialog.close();
    const plans = document.createElement('iframe');
    plans.title = '查看套餐与订阅';
    plans.src = '/workspace/library/#billing';
    dialog.append(title, hint, back, plans);
    dialog.addEventListener('close', () => dialog.remove(), {once:true});
    document.body.append(dialog);
    dialog.showModal();
    back.focus();
  }
  const approvedClicks = new WeakSet();
  document.addEventListener('click', async (event) => {
    if (me?.role !== 'customer' || event.defaultPrevented) return;
    const control = event.target.closest('a[download],#qa-ask');
    if (!control || approvedClicks.has(control)) return;
    const ask = control.id === 'qa-ask';
    if (ask && !q('#qa-question').value.trim()) return;
    if (!ask && !/^\/api\/projects\/[a-f0-9]{24}\/download\//.test(control.pathname)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (control.getAttribute('aria-busy') === 'true') return;
    control.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch('/api/platform/me', {cache:'no-store'});
      if (!response.ok) throw Error('登录已失效，请重新登录。');
      const currentUser = await response.json();
      if (currentUser.id !== me.id) throw Error('账号已切换，请刷新工作台。');
      if (currentUser.free_tier) {
        showSubscription(ask ? '知识问答需要开通订阅' : '导出文件需要开通订阅');
        return;
      }
      if (!currentUser.report_access) throw Error('账号访问期限已结束，请联系管理员。');
      approvedClicks.add(control);
      control.click();
    } catch (error) {
      notify(error.message);
    } finally {
      approvedClicks.delete(control);
      control.removeAttribute('aria-busy');
    }
  }, true);
  async function refreshIsolation() {
    isolationStatus.textContent = '正在读取存储状态…';
    try {
      const response = await fetch('/api/platform/isolation');
      if (!response.ok) throw Error();
      const {mode, storage} = await response.json();
      const modeNote = document.createElement('p');
      modeNote.textContent = mode === 'local'
        ? '本机联合调试。正式环境应为内外账号分别部署单域实例。'
        : '当前为单域实例。检查项目为存储组件是否就绪。';
      const list = document.createElement('ul');
      const checks = [
        ['database_ready', '资料数据库'], ['index_directory_ready', '索引目录'],
        ['originals_directory_ready', '加密原件目录'], ['key_file_ready', '存储密钥文件'],
      ];
      for (const storageDomain of storage) {
        const row = document.createElement('li');
        const label = storageDomain.realm === 'internal' ? '企业内部库' : '对外商用库';
        row.textContent = label + ' · ' + checks.map(([field, title]) =>
          title + (storageDomain[field] ? '已就绪' : '待初始化')).join('、');
        list.append(row);
      }
      isolationStatus.replaceChildren(modeNote, list);
    } catch {
      isolationStatus.textContent = '暂时无法读取存储状态，请关闭后重新展开。';
    }
  }
  isolation.addEventListener('toggle', () => {
    if (isolation.open && !isolation.hidden) refreshIsolation();
  });
  function openPage(page, video='') {
    if (!me || (page==='report' && !me.report_access))return;
    if(typeof editorDirty!=='undefined' && editorDirty && page!=='report') {
      notify('请先保存当前段落修改，再切换知识中心。');return;
    }
    activePage=page;document.body.classList.toggle('platform-center-open',page!=='report');panel.hidden=page==='report';
    isolation.hidden = page !== 'overview' || me.role !== 'superadmin';
    if (isolation.hidden) isolation.open = false;
    for(const button of document.querySelectorAll('[data-platform-page]'))button.setAttribute('aria-current',button.dataset.platformPage===page?'page':'false');
    if(page!=='report') {
      title.textContent=items.find(x=>x[0]===page)?.[1]||'资料与知识中心';
      intro.hidden=page!=='files';
      const context = ['knowledge','qa','jobs'].includes(page) && selected
        ? '?project_id='+encodeURIComponent(selected)+(video?'&video='+encodeURIComponent(video):'') : '';
      const next = new URL('/workspace/library/' + context + '#' + page, location.origin);
      let current;
      try {
        current = frame.contentWindow.location.href;
      } catch {
        current = '';
      }
      if (current !== next.href || ['security','jobs'].includes(page)) {
        if (current === next.href) frame.contentWindow.location.reload();
        else frame.src = next.href;
      }
    }
    q('.breadcrumb').textContent='安设智编 / '+(page==='report'?'报告编制':title.textContent);
    if(page!=='report' && innerWidth<=760&&typeof setSidebarCollapsed==='function')setSidebarCollapsed(true);
  }
  async function refreshAccount() {
    const r=await fetch('/api/platform/me');
    if(!r.ok){q('#login').classList.remove('hidden');q('#splash')?.classList.add('splash-hidden');return false;}
    me=await r.json();q('#login').classList.add('hidden');accountName.textContent=me.name;
    const admin=['superadmin','department_admin'].includes(me.role);
    if (me.role === 'customer') {
      q('#welcome p').textContent = '创建项目后即可导入资料，分章节编写并预览报告。';
    }
    document.body.classList.toggle('platform-billing-only', !me.report_access);
    for(const b of document.querySelectorAll('[data-platform-page]')){
      const target=b.dataset.platformPage;
      b.hidden=(!me.report_access&&!['billing','settings'].includes(target))||(target==='users'&&!admin)||
        (['knowledge','evaluation','audit','overview','security'].includes(target)&&me.role!=='superadmin')||
        (target==='billing'&&me.realm!=='commercial')||(target==='report'&&!me.report_access);
    }
    if(!me.report_access){q('#splash')?.classList.add('splash-hidden');openPage(activePage==='settings'?'settings':'billing');}else openPage(activePage);
    return true;
  }
  async function login(credential=false) {
    q('#login-error').textContent='';
    const payload={realm:q('#platform-realm').value};
    if(credential)payload.credential=q('#platform-credential').value.trim();
    else Object.assign(payload,{username:q('#platform-username').value.trim(),password:q('#password').value});
    try {
      const response=await fetch('/api/login?realm='+payload.realm,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const result=await response.json();if(!response.ok)throw Error(result.error);
      q('#password').value='';q('#platform-credential').value='';
      await refreshAccount();if(me.report_access)await init();
    }catch(error){q('#login-error').textContent=error.message;}
  }
  function offerSetup(pending, select) {
    if (!pending?.length) return;
    const entry = document.createElement('button');
    entry.type = 'button';
    entry.className = 'secondary';
    first.before(entry);
    const form = document.createElement('form');
    form.id = 'owner-setup';
    form.className = loginForm.className;
    form.hidden = true;
    form.innerHTML = '<h1>首次设置</h1><p>请为本机创建主管理员账号。已有公司账号请使用公司提供的网址。</p>' +
      '<label>管理范围<select name="realm"></select></label>' +
      '<label>登录名<input name="username" required minlength="2" maxlength="80" autocomplete="username" placeholder="2–80 个字符，不含空格"></label>' +
      '<label>密码<input name="password" required type="password" autocomplete="new-password" minlength="6" maxlength="256" placeholder="至少 6 位，建议使用更长的独立密码"></label>' +
      '<label>确认密码<input name="confirm" required type="password" autocomplete="new-password" placeholder="再次输入密码"></label>' +
      '<p role="alert"></p><button class="primary" type="submit">创建管理员并进入工作台</button>' +
      '<button type="button" class="secondary">返回登录或注册</button>';
    loginForm.after(form);
    const fields = form.elements;
    const error = form.querySelector('[role="alert"]');
    const submit = form.querySelector('[type="submit"]');
    const back = form.querySelector('[type="button"]');
    for (const realm of pending) {
      if (proofs.has(realm)) fields.realm.add(new Option(realm === 'internal' ? '企业内部管理员' : '商用平台管理员', realm));
    }
    const update = () => {
      entry.hidden = !pending.includes(select.value);
      entry.textContent = select.value === 'internal' ? '首次设置企业内部管理员' : '首次设置商用平台管理员';
    };
    select.addEventListener('change', update);
    update();
    function reset() {
      error.textContent = '';
      fields.username.value = fields.password.value = fields.confirm.value = '';
    }
    fields.realm.onchange = reset;
    back.onclick = () => {
      reset();
      form.hidden = true;
      loginForm.hidden = false;
      q('#platform-username').focus();
    };
    entry.onclick = () => {
      if (!proofs.has(select.value)) {
        q('#login-error').textContent = '请在安装工作台的电脑上重新双击启动工作台，在自动打开的页面完成首次设置。';
        return;
      }
      fields.realm.value = select.value;
      loginForm.hidden = true;
      form.hidden = false;
      fields.username.focus();
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      if (fields.password.value !== fields.confirm.value) {
        error.textContent = '两次输入的密码不一致，请重新确认。';
        return;
      }
      const realm = fields.realm.value;
      submit.disabled = back.disabled = fields.realm.disabled = true;
      error.textContent = '正在创建管理员…';
      try {
        const response = await fetch('/api/platform/setup', {
          method: 'POST', headers: {'Content-Type':'application/json'},
          body: JSON.stringify({realm, proof: proofs.get(realm), username: fields.username.value.trim(), password: fields.password.value})
        });
        if (!response.ok) throw Error((await response.json()).error);
        reset();
        location.reload();
      } catch (e) {
        error.textContent = e.message;
        submit.disabled = back.disabled = fields.realm.disabled = false;
      }
    };
    if (pending.length === select.options.length && proofs.has(select.value)) entry.click();
  }
  fetch('/api/platform/login-options').then((r)=>r.ok?r.json():null).then((value)=>{
    if(!value?.realms?.length)return;
    const select=q('#platform-realm');
    for(const option of [...select.options])if(!value.realms.includes(option.value))option.remove();
    if(value.registration_enabled && value.realms.includes('commercial')){
      window.setupCustomerRegistration(loginForm,q('#platform-username'),q('#password'),select);
    }
    window.setupPasswordRecovery(loginForm,q('#platform-username'),q('#password'),select);
    let updated;
    try {
      const saved = sessionStorage.getItem('anshe-password-updated');
      sessionStorage.removeItem('anshe-password-updated');
      if (saved) updated = JSON.parse(saved);
    } catch { /* Login and first-run setup also work without browser storage. */ }
    if (updated) {
      const {realm, username} = updated;
      window.showPasswordUpdated(loginForm, q('#platform-username'), username);
      if (value.realms.includes(realm)) select.value = realm;
      q('#password').focus();
    }
    offerSetup(value.setup, select);
  }).catch(()=>{q('#login-error').textContent='无法读取登录选项，请刷新后重试。';});
  loginForm.onsubmit=async(event)=>{event.preventDefault();await login();};
  q('#platform-connect').onclick=()=>login(true);
  // Keep project evidence Q&A, retire only the duplicate global KB management UI.
  document.body.classList.add('unified-platform');
  const oldKnowledge=q('#view-knowledge');
  for (const selector of ['#qa-scope', '#rag-scope']) {
    const scope=q(selector);
    scope.querySelector('option[value="public"]')?.remove();
    scope.querySelector('option[value="project"]').textContent='当前报告项目资料';
  }
  const notice=document.createElement('div');notice.className='inline-notice platform-knowledge-note';
  notice.append(document.createTextNode('共享知识的上传、审核和授权已统一到资料与知识中心。编写正文时会检索其中已审核、有权限且满足使用条件的证据。'));
  const go=document.createElement('button');go.type='button';go.className='secondary';go.textContent='打开资料与知识中心';go.onclick=()=>openPage('files');notice.append(go);oldKnowledge.prepend(notice);
  window.addEventListener('message',(event)=>{if(event.origin===location.origin&&event.source===frame.contentWindow&&event.data?.type==='anshe-session-check')refreshAccount();});
  window.addEventListener('message',(event)=>{
    if (event.origin===location.origin && event.source===frame.contentWindow &&
        event.data?.type==='anshe-password-updated' && me) {
      // Discard the previous user's workspace before showing another login.
      try {
        sessionStorage.setItem('anshe-password-updated', JSON.stringify({
          realm:me.realm, username:event.data.username
        }));
      } catch { /* No storage available for the one-time notice. */ }
      location.reload();
      return;
    }
    if (event.origin===location.origin && event.source===frame.contentWindow &&
        event.data?.type==='anshe-subscription-required' && me?.role==='customer') {
      showSubscription(event.data.download ? '下载知识库原件需要开通订阅' : '知识问答需要开通订阅');
    }
    if(event.origin===location.origin && event.source===frame.contentWindow &&
       event.data?.type==='anshe-subscription-activated' && me && !me.report_access)location.reload();
  });
  window.addEventListener('anshe-open-library',()=>openPage('files'));
  for(const b of document.querySelectorAll('[data-focus="maintain"]'))b.hidden=true;
  for(const b of taskButtons){
    if(b.textContent.includes('共用知识维护'))b.classList.add('platform-duplicate-knowledge');
    if(b.textContent.includes('知识问答')) b.classList.add('platform-duplicate-knowledge');
  }
  window.ansheProjectActions=(container,file,project)=>{
    if(!me || file.active===false || file.appendix_mode==='original' || /\.svg$/i.test(file.name))return;
    const ready=file.parsed ?? /^(已读取|已 OCR|参考正文|有页面|抽帧)/.test(file.read_status||'');
    if(!ready && /\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(file.name))return;
    const row=document.createElement('div');
    row.className='project-file-actions';
    if(/\.(mp4|mov|mkv|avi|webm|m4v)$/i.test(file.name))
      row.append(button('视频解析明细',()=>openPage('jobs',file.id),'secondary'));
    if(me.realm==='internal' && ['superadmin','department_admin'].includes(me.role)){
      const share=button('纳入内部知识库',async()=>{
        if(!confirm(`将「${file.name}」${ready?"原件和解析内容纳入内部知识库":"在本地首次解析并纳入内部知识库"}${me.department?'（'+me.department+'）':''}？\n保留项目原件，入库后需审核、授权。`))return;
        share.disabled=true;
        share.textContent='正在纳入…';
        try {
          const result=await post(`/api/platform/project-file/${project.id}/${file.id}/share`,{sha256:file.sha256});
          share.textContent=result.duplicate?'已在内部库':'已纳入 · 待审核';
          notify(result.duplicate?'内部库已有相同文件，已跳过。':'已纳入内部知识库，请到资料与知识中心审核并授权。');
        } catch(e){notify(e.message);share.disabled=false;share.textContent='纳入内部知识库';}
      },'secondary');
      share.disabled=project.busy;
      row.append(share);
    }
    if(row.childNodes.length)container.append(row);
  };
  window.addEventListener('message',async event=>{
    if(event.origin!==location.origin || event.source!==frame.contentWindow ||
       event.data?.type!=='anshe-project' || !/^[a-f0-9]{24}$/.test(event.data.id))return;
    try {await selectProject(event.data.id);openPage('report');await refresh();}
    catch(e){notify(e.message);}
  });
  refreshAccount().then((ok)=>{if(ok&&me.report_access)init();}).catch(()=>{q('#splash')?.classList.add('splash-hidden');q('#login').classList.remove('hidden');});
})();
