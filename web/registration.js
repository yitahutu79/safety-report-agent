// Shared by the integrated workbench and the standalone commercial console.
window.setupCustomerRegistration = function (loginForm, usernameField, passwordField, realmField) {
  const entry = document.createElement("button");
  entry.id = "open-registration";
  entry.type = "button";
  entry.className = "secondary";
  entry.textContent = "注册订阅账号";
  loginForm.querySelector("details").before(entry);

  const form = document.createElement("form");
  form.id = "registration-form";
  form.className = loginForm.className;
  form.hidden = true;
  form.innerHTML = `
    <h1>注册订阅账号</h1>
    <p>注册后即可免费编写报告、预览和检索公开资料。导出成果与 AI 知识问答需要订阅。</p>
    <label>登录名<input name="username" autocomplete="username" placeholder="2–80 个字符，不含空格" minlength="2" maxlength="80" required></label>
    <label>密码<input name="password" type="password" autocomplete="new-password" placeholder="6–256 位" minlength="6" maxlength="256" required></label>
    <label>确认密码<input name="confirm" type="password" autocomplete="new-password" placeholder="再次输入密码" required></label>
    <p id="registration-error" role="alert"></p>
    <button type="submit" class="primary">注册并进入工作台</button>
    <button type="button" class="secondary">返回登录</button>`;
  loginForm.after(form);
  const back = form.querySelector('[type="button"]');
  const submit = form.querySelector('[type="submit"]');
  const error = form.querySelector('[role="alert"]');
  const fields = form.elements;
  function showRegister(open) {
    form.reset();
    error.textContent = "";
    loginForm.querySelector("#login-error").textContent = "";
    form.hidden = !open;
    loginForm.hidden = open;
    if (open) {
      passwordField.value = "";
      loginForm.querySelector("details input").value = "";
      fields.username.focus();
    } else {
      usernameField.focus();
    }
  }
  entry.onclick = () => showRegister(true);
  back.onclick = () => showRegister(false);
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    error.textContent = "";
    const username = fields.username.value.trim();
    const password = fields.password.value;
    if (fields.confirm.value !== password) {
      error.textContent = "两次输入的密码不一致，请重新确认。";
      fields.confirm.focus();
      return;
    }
    submit.disabled = back.disabled = true;
    submit.textContent = "正在注册…";
    try {
      const response = await fetch("/api/register", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({username, password}),
      });
      const result = await response.json();
      if (!response.ok || !result.ok) {
        error.textContent = result.error || "注册未完成，请稍后再试。";
        return;
      }
      showRegister(false);
      if (realmField) realmField.value = "commercial";
      usernameField.value = username;
      passwordField.value = password;
      // Use the regular login flow so session handling and rate limits stay identical.
      loginForm.requestSubmit(loginForm.querySelector("button.primary"));
    } catch {
      error.textContent = "未收到注册结果，请返回登录，用刚才的账号和密码尝试登录。";
    } finally {
      submit.disabled = back.disabled = false;
      submit.textContent = "注册并进入工作台";
    }
  };
};

// Both standalone accounts and the platform use the same two verification flows.
// Keep only the resend deadline in memory, never a password, address or code.
(() => {
  const deadlines = new Map();
  window.setupCodeSender = (button, send, onError) => {
    const key = button.id;
    let pending = false, timer;
    function update() {
      clearTimeout(timer);
      if (!button.isConnected) return;
      const seconds = Math.ceil(((deadlines.get(key) || 0) - Date.now()) / 1000);
      button.disabled = pending || seconds > 0;
      button.textContent = pending ? "发送中…" : seconds > 0 ? seconds + " 秒后重发" : "获取验证码";
      if (seconds > 0) timer = setTimeout(update, 1000);
    }
    button.onclick = async () => {
      if (button.disabled || pending) return;
      pending = true;
      update();
      try {
        if (await send()) deadlines.set(key, Date.now() + 60000);
      } catch (err) {
        onError(err);
      } finally {
        pending = false;
        update();
      }
    };
    update();
  };

  window.showPasswordUpdated = (loginForm, usernameField, username) => {
    loginForm.reset();
    usernameField.value = username;
    loginForm.querySelector("#login-error").textContent = "";
    loginForm.querySelector("#login-success")?.remove();
    const notice = document.createElement("p");
    notice.id = "login-success";
    notice.setAttribute("role", "status");
    notice.textContent = "密码已更新，请使用新密码重新登录。";
    loginForm.querySelector("h1").after(notice);
    function clear() {
      notice.remove();
      loginForm.removeEventListener("input", clear);
      loginForm.removeEventListener("submit", clear);
      loginForm.removeEventListener("click", activate);
    }
    const activate = event => { if (event.target.closest("button")) clear(); };
    loginForm.addEventListener("input", clear);
    loginForm.addEventListener("submit", clear);
    loginForm.addEventListener("click", activate);
  };

  window.setupPasswordRecovery = (loginForm, usernameField, passwordField, realmField) => {
    const entry = document.createElement("button");
    entry.type = "button";
    entry.id = "open-recovery";
    entry.textContent = "忘记密码？";
    loginForm.querySelector("button.primary").after(entry);
    const form = document.createElement("form");
    form.id = "recovery-form";
    form.className = loginForm.className;
    form.hidden = true;
    form.innerHTML = `
      <h1>找回密码</h1>
      <p>使用账号已验证的邮箱。未绑定邮箱或无法收信时，请联系管理员。</p>
      ${realmField ? '<label>账号类型<select name="realm"></select></label>' : ''}
      <label>登录名<input name="username" autocomplete="username" required minlength="2" maxlength="80"></label>
      <label>已绑定的邮箱<input name="email" type="email" autocomplete="email" maxlength="254" required></label>
      <label for="recovery-code">邮箱验证码</label>
      <div class="verification-row">
        <input id="recovery-code" name="code" autocomplete="one-time-code" inputmode="numeric" pattern="[0-9]{8}" maxlength="8" placeholder="8 位数字" required>
        <button id="recovery-send" type="button">获取验证码</button>
      </div>
      <p role="status" id="recovery-message"></p>
      <label>新密码<input name="password" type="password" autocomplete="new-password" placeholder="至少 6 位" minlength="6" maxlength="256" required></label>
      <label>确认新密码<input name="confirm" type="password" autocomplete="new-password" placeholder="再次输入新密码" maxlength="256" required></label>
      <button id="recovery-submit" type="submit" class="primary">重设密码</button>
      <button id="recovery-back" type="button" class="secondary">返回登录</button>`;
    loginForm.after(form);
    const fields = form.elements;
    const submit = form.querySelector("#recovery-submit");
    const back = form.querySelector("#recovery-back");
    const feedback = form.querySelector("#recovery-message");
    const send = form.querySelector("#recovery-send");
    function tell(text, error = false) {
      feedback.classList.toggle("verification-error", error);
      feedback.textContent = text;
    }
    function lock(busy) {
      for (const field of fields) if (field !== send) field.disabled = busy;
    }
    function account() {
      return {
        ...(realmField ? {realm: fields.realm.value} : {}),
        username: fields.username.value.trim(),
        email: fields.email.value.trim(),
      };
    }
    async function post(operation, data) {
      const query = data.realm ? "?realm=" + encodeURIComponent(data.realm) : "";
      const response = await fetch("/api/recovery/" + operation + query, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(data),
      });
      const value = await response.json().catch(() => ({}));
      if (!response.ok || !value.ok) {
        throw Error(value.error || "操作未完成，请稍后重试或联系管理员。");
      }
    }
    entry.onclick = () => {
      form.reset();
      tell("");
      if (realmField) {
        fields.realm.replaceChildren(...Array.from(realmField.options, option => option.cloneNode(true)));
        fields.realm.value = realmField.value;
      }
      fields.username.value = usernameField.value.trim();
      passwordField.value = "";
      const credential = loginForm.querySelector("details input");
      if (credential) credential.value = "";
      loginForm.querySelector("#login-error").textContent = "";
      loginForm.hidden = true;
      form.hidden = false;
      (fields.username.value ? fields.email : fields.username).focus();
    };
    function close(success) {
      const {username, realm} = account();
      form.reset();
      form.hidden = true;
      loginForm.hidden = false;
      if (success) window.showPasswordUpdated(loginForm, usernameField, username);
      if (realmField) {
        realmField.value = realm;
        realmField.dispatchEvent(new Event("change"));
      }
      (success ? passwordField : usernameField).focus();
    }
    back.onclick = () => close(false);
    for (const field of [fields.realm, fields.username, fields.email]) {
      if (field) field.oninput = () => { fields.code.value = ""; tell(""); };
    }
    window.setupCodeSender(send, async () => {
      if (submit.disabled) return false;
      if (!fields.username.reportValidity() || !fields.email.reportValidity()) return false;
      tell("");
      lock(true);
      try {
        await post("request", account());
      } finally {
        lock(false);
      }
      fields.code.value = "";
      tell("如果账号与已绑定的邮箱匹配，你将收到 8 位验证码。10 分钟内有效，仅可使用一次。");
      fields.code.focus();
      return true;
    }, error => tell(error.message, true));
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled) return;
      if (fields.password.value !== fields.confirm.value) {
        tell("两次输入的密码不一致，请重新确认。", true);
        fields.confirm.focus();
        return;
      }
      tell("");
      lock(true);
      try {
        await post("reset", {...account(), code: fields.code.value, password: fields.password.value});
        close(true);
      } catch (error) {
        tell(error.message, true);
        fields.code.focus();
      } finally {
        lock(false);
      }
    };
  };
})();
