"""One local entry point: reuse/start the service, then open the paired extension."""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def service_ready(root=ROOT):
    try:
        pair = json.loads((root / '.jobclaw/extension-pairing.json').read_text(encoding='utf-8'))
        if not re.fullmatch(r'http://127\.0\.0\.1:\d{4,5}', pair['endpoint']):
            return False
        req = urllib.request.Request(pair['endpoint']+'/health', headers={'Authorization':'Bearer '+pair['token']})
        with urllib.request.urlopen(req, timeout=1) as response:
            return json.load(response).get('ok') is True
    except (OSError, ValueError, KeyError):
        return False


def ensure_service(root=ROOT):
    if service_ready(root):
        return
    folder = root / 'work'
    folder.mkdir(exist_ok=True)
    with (folder/'launcher-service.log').open('ab') as log:
        process = subprocess.Popen([str(root/'.venv/Scripts/python.exe'), '-m', 'jobclaw.cli', 'serve',
                                    '--profile', 'profiles/me.yaml'], cwd=root, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    for _ in range(40):
        if service_ready(root):
            return
        if process.poll() is not None:
            raise RuntimeError('本地服务启动失败，请查看 work/launcher-service.log')
        time.sleep(.25)
    raise RuntimeError('本地服务启动超时，请查看 work/launcher-service.log')


def panel_url(root=ROOT):
    try:
        client = json.loads((root/'.jobclaw/extension-client.json').read_text(encoding='utf-8'))
        extension_id = client['extension_id']
        if re.fullmatch('[a-p]{32}', extension_id):
            return f'chrome-extension://{extension_id}/panel.html'
    except (OSError, ValueError, KeyError):
        pass
    return 'chrome://extensions/'


def main():
    ensure_service()
    if '--service-only' in sys.argv: return
    paths = [shutil.which('chrome')]
    paths.extend(str(Path(os.environ.get(key, ''))/'Google/Chrome/Application/chrome.exe')
                 for key in ('PROGRAMFILES', 'PROGRAMFILES(X86)', 'LOCALAPPDATA'))
    chrome = next((path for path in paths if path and Path(path).is_file()), None)
    if not chrome:
        raise RuntimeError('服务已启动，请手动打开普通Chrome中的JobClaw扩展。')
    subprocess.Popen([chrome, panel_url()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print('本地服务已就绪，已打开Chrome。首次使用请点击JobClaw扩展完成一次配对。')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(str(exc))
        sys.exit(1)


def autostart(enabled=None, root=ROOT):
    import winreg
    command = subprocess.list2cmdline([str(root/'.venv/Scripts/pythonw.exe'),str(root/'jobclaw/launcher.py'),'--service-only'])
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Run',0,winreg.KEY_READ|winreg.KEY_SET_VALUE) as key:
        if enabled is True: winreg.SetValueEx(key,'JobClawLocalService',0,winreg.REG_SZ,command)
        elif enabled is False:
            try: winreg.DeleteValue(key,'JobClawLocalService')
            except FileNotFoundError: pass
        try: current=winreg.QueryValueEx(key,'JobClawLocalService')[0]
        except FileNotFoundError: current=None
    return {'enabled':current==command}
