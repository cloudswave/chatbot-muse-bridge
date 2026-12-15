#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""钉钉扫码创建机器人（device flow），与钉钉官方 OpenClaw connector 同一注册协议：

    POST https://oapi.dingtalk.com/app/registration/init   {"source": "openClaw"} -> nonce
    POST https://oapi.dingtalk.com/app/registration/begin  {"nonce": ...}
        -> device_code + verification_uri_complete（渲染成二维码给机主扫）
    POST https://oapi.dingtalk.com/app/registration/poll   {"device_code": ...}
        -> WAITING / SUCCESS(client_id+client_secret) / FAIL / EXPIRED

用法：
    register_qr.py begin   # 生成二维码 state/registration-qr.png，打印授权链接与有效期
    register_qr.py poll    # 后台轮询；成功后把凭证写进 state/credentials.json（0600）

凭证和 device_code 只落盘到 state/（0600），绝不打印到 stdout/日志。
扫码页会显示 OpenClaw 品牌：钉钉把这个注册入口统一命名为 OpenClaw 流程，
机器人实际连到本机这个桥，凭证只回到这台机器。
"""

import json
import os
import sys
import time

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(ROOT, 'state')
REG_PATH = os.path.join(STATE, 'registration.json')
QR_PATH = os.path.join(STATE, 'registration-qr.png')
CRED_PATH = os.path.join(STATE, 'credentials.json')
BASE = 'https://oapi.dingtalk.com'
SOURCE = 'openClaw'


def atomic_write_json(path, obj, mode=0o600):
    tmp = '%s.tmp-%d' % (path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def api_post(path, payload):
    last_err = None
    for attempt in range(3):
        try:
            resp = requests.post(BASE + path, json=payload, timeout=30)
            break
        except requests.RequestException as e:
            last_err = e
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError('registration API returned non-object: %r' % (data,))
    # 兼容 {..} 与 {"data": {..}} / {"result": {..}} 两种包装
    for key in ('data', 'result'):
        inner = data.get(key)
        if isinstance(inner, dict) and inner:
            merged = dict(data)
            merged.update(inner)
            return merged
    return data


def begin():
    os.makedirs(STATE, exist_ok=True)
    init = api_post('/app/registration/init', {'source': SOURCE})
    nonce = str(init.get('nonce') or '').strip()
    if not nonce:
        print(json.dumps({'ok': False, 'error': 'init missing nonce',
                          'keys': sorted(init.keys())}))
        return 1
    begin_data = api_post('/app/registration/begin', {'nonce': nonce})
    device_code = str(begin_data.get('device_code') or '').strip()
    uri = str(begin_data.get('verification_uri_complete') or '').strip()
    if not device_code or not uri:
        print(json.dumps({'ok': False, 'error': 'begin missing device_code/uri',
                          'keys': sorted(begin_data.keys())}))
        return 1
    try:
        expires_in = int(begin_data.get('expires_in') or 7200)
    except (TypeError, ValueError):
        expires_in = 7200
    try:
        interval = int(begin_data.get('interval') or 5)
    except (TypeError, ValueError):
        interval = 5
    interval = max(3, min(interval, 30))
    atomic_write_json(REG_PATH, {
        'device_code': device_code,
        'verification_uri_complete': uri,
        'created_at': int(time.time()),
        'expires_in': expires_in,
        'interval': interval,
    })
    import qrcode
    img = qrcode.make(uri)
    img.save(QR_PATH)
    os.chmod(QR_PATH, 0o600)
    print(json.dumps({'ok': True, 'verification_uri_complete': uri,
                      'expires_in': expires_in, 'interval': interval,
                      'qr_path': QR_PATH}, ensure_ascii=False))
    return 0


def poll():
    try:
        with open(REG_PATH, 'r', encoding='utf-8') as f:
            reg = json.load(f)
    except (OSError, ValueError):
        print('no registration in progress')
        return 1
    device_code = reg.get('device_code')
    interval = max(3, min(int(reg.get('interval') or 5), 30))
    deadline = reg.get('created_at', int(time.time())) + min(int(reg.get('expires_in') or 7200), 7200)
    last_status = None
    while time.time() < deadline:
        try:
            data = api_post('/app/registration/poll', {'device_code': device_code})
        except Exception as e:  # transient network error: keep polling until deadline
            print('poll error (retrying): %s' % e, flush=True)
            time.sleep(interval)
            continue
        status = str(data.get('status') or '').strip().upper()
        if status != last_status:
            print('status: %s' % (status or 'UNKNOWN'), flush=True)
            last_status = status
        if status == 'SUCCESS':
            client_id = str(data.get('client_id') or '').strip()
            client_secret = str(data.get('client_secret') or '').strip()
            if not client_id or not client_secret:
                print('SUCCESS but credentials missing, keys=%s' % sorted(data.keys()))
                return 1
            atomic_write_json(CRED_PATH, {'clientId': client_id,
                                          'clientSecret': client_secret})
            for p in (REG_PATH, QR_PATH):
                try:
                    os.remove(p)
                except OSError:
                    pass
            print('SUCCESS: credentials written to state/credentials.json')
            return 0
        if status in ('FAIL', 'EXPIRED'):
            print('%s: %s' % (status, data.get('fail_reason') or ''))
            return 2
        time.sleep(interval)
    print('EXPIRED: local deadline reached')
    return 2


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'begin':
        sys.exit(begin())
    if cmd == 'poll':
        sys.exit(poll())
    print('usage: register_qr.py begin|poll')
    sys.exit(1)
