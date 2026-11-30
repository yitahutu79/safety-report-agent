"""Run interactively on the web server; never pass a password on the command line."""
import getpass
import os
from pathlib import Path


def main():
    target = Path('/etc/safety-report-agent.env')
    if target.exists():
        raise SystemExit('访问密码配置已存在；本工具不覆盖已有凭据。')
    password = getpass.getpass('设置报告演示站访问密码（至少12位，不会显示）：')
    if len(password) < 12 or any(c in password for c in '\r\n\x00'):
        raise SystemExit('密码至少12位，不能包含换行或空字符；尚未保存。')
    if getpass.getpass('再次输入确认：') != password:
        raise SystemExit('两次输入不同；尚未保存。')
    value = password.replace('\\', '\\\\').replace('"', '\\"')
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
        output.write('APP_PASSWORD="' + value + '"\n')
    print('访问密码已保存（权限600）；未启动服务或修改域名。')


if __name__ == '__main__':
    main()
