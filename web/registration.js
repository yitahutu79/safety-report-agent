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
    <label>密码<input name="password" type="password" autocomplete="new-password" placeholder="12–256 位" minlength="12" maxlength="256" required></label>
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
