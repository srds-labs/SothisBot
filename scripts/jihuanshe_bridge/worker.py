"""本机 HTTP → 已授权 OPPO → 集换社会话。接口只接受搜卡名和查版本价。"""
import asyncio
import hmac
import json
import logging
import os
import re
import select
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import frida
import frida_tools

from phone import BASE, Phone

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sothis_bot.features.card_prices.japanese import japanese_minimum
from sothis_bot.features.card_prices.models import CardVersion

SUPPORTED_RUNTIME_SHA256 = {
    '9b9257b9d57c5ebed49b24d7802f6d15de8c2bc896d723f8c994aabad7b0b87c': '8.0.79',
    'a88cb7b86e05eb0b814b6d21b48a49bd05cdc3aa69e17a232d7323eb22a7f395': '8.0.80',
}
SESSION_CHECK_INTERVAL = 10
PANEL_IDLE_SECONDS = 20
PANEL_RELEASE_SECONDS = 6  # 手机端每 5 秒检查一次 stop。
SESSION_RETRY_INTERVAL = 5
BLOCKED_RETRY_INTERVAL = 30
PRICE_CHECK_INTERVAL = 60
# 典型超时、重建和重查共约 38 秒，给 90 秒客户端留出执行时间。
PRICE_QUEUE_TIMEOUT = 42
PROGRESS_TIMEOUT = 240
# 只确认当前 JS 环境可执行且已登录，不调用 cloudRequest，也不返回登录凭据。
SESSION_PROBE = '''(function(){
    let ready=false;
    try { ready=typeof require('api/cloud.js').cloudRequest==='function'
        && Boolean(getApp().globalData.jwt); } catch (_) {}
    globalThis.__codexJhsFastProbe={status:'done',ready};
    return JSON.stringify({status:'started'});
})()'''


def rpc(operation):
    cancel = frida.Cancellable()
    timer = threading.Timer(25, cancel.cancel)
    timer.start()
    cancel.push_current()
    try:
        return operation()
    finally:
        cancel.pop_current()
        timer.cancel()


class SourceValidationError(ValueError):
    """仅使用代码内定义的原因码，允许安全记录与区分重试策略。"""


class RuntimeCompatibilityError(RuntimeError):
    """运行库尚未验证；不能按临时网络故障报告。"""


class UnlockRequiredError(RuntimeError):
    """系统要求用户正常解锁，后台等待而不操作凭据。"""


def notify_systemd(message):
    address = os.getenv('NOTIFY_SOCKET')
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            connection.connect('\0' + address[1:] if address.startswith('@') else address)
            connection.sendall(message.encode('ascii'))


def supervise(worker, stop_event):
    while not stop_event.wait(10):
        if worker.watchdog_ready():
            notify_systemd('WATCHDOG=1')
        else:
            logging.error('bridge progress stalled; requesting supervised restart')
            notify_systemd('WATCHDOG=trigger')
            return


def render_query(template, payload):
    code = (BASE / template).read_text(encoding='utf-8')
    if template == 'market.js':
        for name in ('listings', 'listing-details', 'prefetch'):
            source = (BASE / (name + '.js')).read_text(encoding='utf-8')
            code = code.replace('/*' + name + '*/', source)
    return code.replace('__INPUT__', json.dumps(payload, ensure_ascii=True))


class PhoneQueue:
    """普通请求先排队，后台只在无人排队时取锁。健康检查仍使用原来的非阻塞锁。"""
    def __init__(self, lock):
        self.lock = lock
        self.guard = threading.Lock()
        self.waiters = 0

    def waiting(self):
        with self.guard:
            return self.waiters > 0

    def acquire(self, background, timeout=10):
        if background:
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                with self.guard:
                    if not self.waiters and self.lock.acquire(blocking=False):
                        return True
                time.sleep(.025)
            return False
        with self.guard:
            self.waiters += 1
        try:
            return self.lock.acquire(timeout=timeout)
        finally:
            with self.guard:
                self.waiters -= 1


class EndPrefetch(Exception):
    pass


def collect_market(version, first, read, waiting, progress):
    """复用查价算法规划下一批。只返回原始整批，最终的品相过滤和报价仍在调用端。"""
    pages, sellers = [], []
    result = {'pages': first['pages'], 'prefetched_pages': pages, 'prefetched_sellers': sellers}

    async def post(path, payload):
        if payload.get('pages') == [1]:
            return first
        # 只有最低价算法接受上一批数据后才会请求下一批。
        progress()
        if waiting():
            result['yielded'] = True
            raise EndPrefetch
        page_request = path == '/v1/listings'
        ids = payload['pages' if page_request else 'seller_ids']
        if not 1 <= len(ids) <= 5 or any(type(i) is not int or not 0 < i < 2**53 for i in ids):
            raise EndPrefetch
        data = read(payload)
        key, field = ('pages', 'current_page') if page_request else ('sellers', 'seller_id')
        rows = data[key]
        if len(rows) != len(ids) or {row[field] for row in rows} != set(ids):
            raise EndPrefetch
        (pages if page_request else sellers).extend(rows)
        return data

    try:
        asyncio.run(japanese_minimum(post, version))
        progress()  # 最后一批，含有效的空库存。
    except EndPrefetch:
        pass
    except Exception as error:
        logging.warning('market prefetch interrupted: %s', type(error).__name__)
    return result


class Worker:
    def __init__(self):
        self.phone = Phone()
        self.on_demand = os.getenv('JHS_ON_DEMAND', '0') == '1'
        self.directory = Path(os.environ['JHS_STATE_DIR'])
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_file = self.directory / 'phone-session.json'
        self.sleep_file = self.directory / 'restore-sleep'
        self.keep_foreground = os.getenv('JHS_KEEP_FOREGROUND', '0') == '1'
        self.panel_input = None
        self.panel_started_at = self.panel_stopped_at = float('-inf')
        self.dark_panel = self.keep_foreground and os.getenv('JHS_DARK_PANEL', '0') == '1'
        self.session = self.script = self.device = None
        self.identity = None
        self.last_failure = 0.0
        self.session_failure_reason = None
        self.lock = threading.Lock()
        self.maintenance_progress = time.monotonic()
        self.operation_started = None
        self.health_guard = threading.Lock()
        self.last_scan = self.last_display_refresh = float('-inf')
        self.health = {'ok': None, 'checked_at': 0, 'version': None, 'price_checked_at': 0}
        self.health_version_id = int(os.getenv('JHS_HEALTH_VERSION_ID', '119467'))
        self._transport_generation = (self.phone.tunnel_generation()
                                      if getattr(self.phone, 'transport', None) == 'ssh' else None)
        bridge = (Path(frida_tools.__file__).parent / 'bridges/java.js').read_text(encoding='utf-8')
        self.java = 'var Java=(function(){' + bridge + ';return bridge;})();\n'
        # 异常退出后，先清理由本服务记录且启动时钟仍一致的旧探针进程。
        if self.state_file.exists():
            try:
                identity = json.loads(self.state_file.read_text(encoding='utf-8'))
                if (not isinstance(identity, dict) or type(identity.get('pid')) is not int
                        or identity['pid'] <= 0 or not isinstance(identity.get('ticks'), str)
                        or not identity['ticks'].isascii() or not identity['ticks'].isdigit()
                        or not isinstance(identity.get('name'), str)
                        or not re.fullmatch(r'com\.tencent\.mm:appbrand[0-9]+', identity['name'])):
                    raise ValueError('invalid saved identity')
                self.identity = identity
            except (OSError, ValueError):
                logging.warning('saved phone identity unavailable; no old process will be killed')

    def save_identity(self):
        temporary = self.state_file.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.identity), encoding='utf-8')
        temporary.replace(self.state_file)

    def drop(self):
        try:
            if self.script:
                # 已排队的 Java 回调不能提前释放；只在核对后的进程退出时释放。
                self.script.eternalize()
        except Exception:
            pass
        try:
            if self.session:
                self.session.detach()
        except Exception:
            pass
        self.script = self.session = None
        if self.identity:
            self.phone.kill_owned(self.identity)
        self.identity = None
        self.state_file.unlink(missing_ok=True)

    def unlock(self):
        self.phone.adb('shell', 'input', 'keyevent', '224')
        self.phone.adb('shell', 'wm', 'dismiss-keyguard', check=False)
        time.sleep(1)
        if self.phone.locked():
            raise UnlockRequiredError('user unlock required')

    def recover(self):
        if time.monotonic() - self.last_failure < SESSION_RETRY_INTERVAL:
            raise RuntimeError('recovery cooling down')
        self.health = {**getattr(self, 'health', {}), 'ok': False,
                       'reason': 'recovering', 'checked_at': time.time()}
        was_locked = was_asleep = None
        context_ready = False
        sleep_file = getattr(self, 'sleep_file', None)
        started = time.monotonic()
        stage = 'connect'
        try:
            self.phone.connect()
            if self.phone.user_unlocked() is False:
                raise UnlockRequiredError('first unlock required')
            stage = 'drop_context'
            self.drop()
            stage = 'start_frida'
            self.phone.start_server()
            self.device = frida.get_device_manager().add_remote_device(f'127.0.0.1:{self.phone.port}')
            stage = 'keyguard'
            was_locked = self.phone.locked()
            was_asleep = bool(sleep_file and sleep_file.exists()) or self.phone.asleep()
            if was_asleep is True:
                if sleep_file:
                    sleep_file.touch(mode=0o600)
                self.phone.adb('shell', 'input', 'keyevent', '224')
            if was_locked:
                stage = 'unlock'
                self.unlock()
            stage = 'open_miniapp'
            pid = self.phone.open_miniapp()
            stage = 'process_identity'
            self.identity = self.phone.identity(pid)
            if not self.identity:
                raise RuntimeError('process identity unavailable')
            self.save_identity()
            self.phone.unfreeze(pid)
            stage = 'attach_runtime'
            self.session = self.device.attach(pid)
            # 页面刚出现时运行库也可能尚未加载；只等待实际就绪条件。
            probe = self.session.create_script('''rpc.exports.path=()=>new Promise((resolve,reject)=>{
                const deadline=Date.now()+15000;
                function check(){
                    const module=Process.findModuleByName('libwxa-runtime-binding.so');
                    if(module){resolve(module.path);return;}
                    if(Date.now()>=deadline){reject(new Error('runtime not ready'));return;}
                    setTimeout(check,100);
                }check();
            });''')
            try:
                stage = 'runtime_version'
                probe.load()
                path = rpc(probe.exports_sync.path)
                import shlex
                digest = self.phone.root('sha256sum ' + shlex.quote(path)).split()[0]
                if digest not in SUPPORTED_RUNTIME_SHA256:
                    raise RuntimeCompatibilityError('WeChat runtime version changed')
            finally:
                probe.unload()
            stage = 'business_context'
            self.script = self.session.create_script(self.java + (BASE / 'agent.js').read_text(encoding='utf-8'))
            self.script.on('message', lambda m, d: logging.warning('agent error') if m.get('type') == 'error' else None)
            self.script.load()
            ready_started = time.monotonic()
            if not rpc(self.script.exports_sync.init).get('ready'):
                raise RuntimeError('business context unavailable')
            context_ready = True
            self.maintain_display('start')
            self.session_failure_reason = None
            logging.info('phone context recovered seconds=%.2f readiness_seconds=%.2f',
                         time.monotonic() - started, time.monotonic() - ready_started)
        except Exception as error:
            self.session_failure_reason = (
                'awaiting_unlock' if isinstance(error, UnlockRequiredError)
                else 'runtime_unsupported' if isinstance(error, RuntimeCompatibilityError)
                else {'connect': 'connection', 'runtime_version': 'runtime_unavailable',
                      'business_context': 'business_context'}.get(stage, 'session')
            )
            # 阶段名来自固定枚举，不记录异常正文或手机返回的敏感内容。
            logging.warning('phone recovery failed stage=%s error=%s', stage, type(error).__name__)
            self.last_failure = time.monotonic()
            self.drop()
            raise
        finally:
            if was_locked is not None and not (context_ready and getattr(self, 'keep_foreground', False)):
                # UI 恢复只在会话丢失时运行，保留进入恢复前的锁屏状态。
                try:
                    self.phone.adb('shell', 'input', 'keyevent', '3')
                except Exception:
                    logging.warning('phone home restoration unavailable')
                if was_locked or was_asleep is True:
                    try:
                        self.phone.adb('shell', 'input', 'keyevent', '223')
                    except Exception:
                        logging.warning('phone sleep restoration pending')
                    else:
                        if sleep_file:
                            sleep_file.unlink(missing_ok=True)

    def maintain_display(self, action):
        if not getattr(self, 'dark_panel', False):
            return
        try:
            if action == 'stop':
                self.stop_display()
                return
            snapshot = self.phone.panel_snapshot(self.identity['pid'])
            if snapshot is None:
                if self.panel_input is not None or action == 'start':
                    self.stop_display()
                return
            stamp, idle, stay_on = snapshot
            # 电源键亮屏不会释放旧监护锁。先让旧监护退出，避免 start 仅续期。
            if ((self.panel_input is not None and stamp != self.panel_input)
                    or (action == 'start' and stay_on and self.panel_input is None)):
                self.stop_display()
                return
            now = time.monotonic()
            if idle < PANEL_IDLE_SECONDS or now - self.panel_stopped_at < PANEL_RELEASE_SECONDS:
                return
            # 充电常亮只是间接信号。即使设置本来就是 3，也定期以幂等 start
            # 接管已退出的监护；存活的监护持有独占锁，不会再次关面板。
            if self.panel_input is None or not stay_on or now - self.panel_started_at >= 60:
                self.phone.foreground_display('start')
                self.panel_input = stamp
                self.panel_started_at = now
                logging.info('foreground display start requested')
            else:
                self.phone.foreground_display('refresh')
        except Exception:
            # 显示管理失败不销毁可用的查价会话；手机端租约会恢复面板。
            logging.warning('foreground display operation unavailable action=%s', action)

    def stop_display(self):
        self.phone.foreground_display('stop')
        self.panel_input = None
        self.panel_stopped_at = time.monotonic()
        logging.info('foreground display stop requested')

    def pause_background(self):
        if self.script:
            try:
                if not self.phone.mini_foreground():
                    rpc(lambda: self.script.exports_sync.lifecycle('pause'))
            except Exception:
                pass

    def warmup(self):
        # 启动时准备一次；实际查价验证由 update_health 管理。
        started = time.monotonic()
        try:
            self.recover()
            logging.info('startup warmup ready seconds=%.2f', time.monotonic() - started)
        except Exception as error:
            logging.warning('startup warmup failed: %s', type(error).__name__)
        finally:
            self.pause_background()

    def probe_session(self):
        self.phone.unfreeze(self.identity['pid'])
        rpc(lambda: self.script.exports_sync.lifecycle('resume'))
        result = rpc(lambda: self.script.exports_sync.query(SESSION_PROBE))
        return result.get('status') == 'done' and result.get('ready') is True

    def scan_recent(self):
        return (self.health.get('ok') is True
                and time.monotonic() - getattr(self, 'last_scan', float('-inf')) < SESSION_CHECK_INTERVAL)

    def scan_progress(self):
        """仅在持有手机锁且收到新的有效批次后调用。断线及重连仍须重新验证。"""
        now = time.monotonic()
        with self.health_guard:
            if self.health.get('ok') is not True:
                return
            stamp = time.time()
            self.last_scan = now
            self.operation_started = now
            self.health = {**self.health, 'checked_at': stamp, 'price_checked_at': stamp,
                           'scan_checked_at': stamp}
        # 关屏租约为 120 秒。长时间连续扫描不能依赖空闲检查续租。
        if now - self.last_display_refresh >= 30:
            self.maintain_display('refresh')
            self.last_display_refresh = now

    def check_session(self):
        """与用户查询互斥；忙时跳过，失效时最多恢复一次。"""
        if self.scan_recent() or not self.lock.acquire(blocking=False):
            return None
        if self.scan_recent():
            self.lock.release()
            return None
        connected = False
        started = time.monotonic()
        recovered = False
        self.session_failure_reason = 'connection'
        try:
            if self.phone.transport == 'ssh' and self.phone.tunnel_generation() is None:
                return False
            self.phone.connect()
            connected = True
            self.session_failure_reason = 'session'
            ready = False
            if self.script and self.identity and self.phone.identity(self.identity['pid']) == self.identity:
                try:
                    ready = self.probe_session()
                except Exception as error:
                    logging.warning('background session probe failed: %s', type(error).__name__)
            if not ready:
                self.recover()
                recovered = True
                if not self.probe_session():
                    raise RuntimeError('business context unavailable')
            logging.info('background session ready recovered=%s seconds=%.2f',
                         recovered, time.monotonic() - started)
            self.session_failure_reason = None
            self.maintain_display('refresh')
            self.last_display_refresh = time.monotonic()
            return True
        except Exception as error:
            logging.warning('background session check failed: %s', type(error).__name__)
            return False
        finally:
            try:
                if connected:
                    self.pause_background()
            finally:
                self.lock.release()

    def update_health(self, session_ready):
        """复用会话检查；按需模式不主动查价。"""
        if (getattr(self, 'on_demand', False) is True):
            return
        if session_ready is None or not self.lock.acquire(blocking=False):
            return
        if self.scan_recent():
            self.lock.release()
            return
        previous = self.health
        status = {**previous, 'ok': False, 'checked_at': time.time(),
                  'reason': getattr(self, 'session_failure_reason', None) or 'session'}
        try:
            if not session_ready:
                return
            status['version'] = self.phone.wechat_version()
            status['reason'] = 'price'
            due = (status['version'] != previous.get('version')
                   or not previous.get('ok')
                   or time.time() - previous.get('price_checked_at', 0) >= PRICE_CHECK_INTERVAL)
            if due:
                result = self.prices([self.health_version_id])
                rows = result.get('prices', [])
                if (len(rows) != 1 or rows[0].get('id') != self.health_version_id
                        or rows[0].get('error')
                        or not all(k in rows[0] for k in ('min_price', 'market_price'))):
                    raise RuntimeError('price probe failed')
                # 无在售价格也是有效响应；不把无货当作服务故障。
                status['price_checked_at'] = time.time()
            status.update(ok=True, reason='ready')
        except Exception as error:
            logging.warning('health check failed reason=%s error=%s', status['reason'], type(error).__name__)
        finally:
            status['checked_at'] = time.time()
            self.health = status
            self.pause_background()
            self.lock.release()

    def wait_for_check(self, stop_event, delay):
        if self.phone.transport != 'ssh':
            return stop_event.wait(delay)
        deadline = time.monotonic() + delay
        while True:
            generation = self.phone.tunnel_generation()
            if generation != self._transport_generation:
                self._transport_generation = generation
                with self.health_guard:
                    self.last_scan = float('-inf')
                    self.health = {**self.health, 'ok': False, 'checked_at': time.time(),
                                   'reason': 'recovering' if generation else 'connection'}
                if generation is not None:
                    # 新连接不继承断线前的冷却；实际会话和价格检查通过后才恢复健康。
                    self.last_failure = float('-inf')
                    logging.info('SSH tunnel reconnected; checking session immediately')
                    return stop_event.wait(0)
                logging.warning('SSH tunnel listener unavailable')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return stop_event.wait(0)
            if stop_event.wait(min(1, remaining)):
                return True

    def maintain_session(self, stop_event):
        if (getattr(self, 'on_demand', False) is True):
            while not stop_event.wait(10):
                self.maintenance_progress = time.monotonic()
            return
        delay = SESSION_CHECK_INTERVAL
        logging.info('background session checks enabled interval_seconds=%d', delay)
        while not self.wait_for_check(stop_event, delay):
            try:
                result = self.check_session()
                self.update_health(result)
            except Exception as error:
                logging.error('background maintenance failed: %s', type(error).__name__)
                self.health = {**self.health, 'ok': False, 'checked_at': time.time(), 'reason': 'maintenance'}
                result = False
            finally:
                self.maintenance_progress = time.monotonic()
            if result is None:
                # 用户查询占锁时很快再试，不能丢掉刚到达的回连唤醒。
                delay = 1
            elif result is True and self.health.get('ok') is True:
                delay = SESSION_CHECK_INTERVAL
            else:
                delay = (BLOCKED_RETRY_INTERVAL if self.health.get('reason') in {
                    'awaiting_unlock', 'runtime_unsupported', 'connection'
                } else SESSION_RETRY_INTERVAL)
                logging.warning('background session retry seconds=%d', delay)

    def watchdog_ready(self, *, now=None):
        now = time.monotonic() if now is None else now
        return (0 <= now - self.maintenance_progress < PROGRESS_TIMEOUT
                and (self.operation_started is None
                     or 0 <= now - self.operation_started < PROGRESS_TIMEOUT))

    def query(self, template: str, payload: dict, *, on_ready=None):
        if not (getattr(self, 'on_demand', False) is True):
            return self.execute_query(template, payload, on_ready=on_ready)
        pause = self.directory / 'request-paused'
        if pause.exists():
            raise RuntimeError('manual review required')
        budget = self.directory / 'request-budget.json'
        day = time.strftime('%Y-%m-%d', time.gmtime())
        usage = json.loads(budget.read_text()) if budget.exists() else {}
        count = usage.get('count', 0) if usage.get('day') == day else 0
        if count >= 30:
            raise RuntimeError('daily request budget exhausted')
        temporary = budget.with_suffix('.tmp')
        temporary.write_text(json.dumps({'day': day, 'count': count + 1}))
        temporary.replace(budget)
        try:
            result = self.execute_query(template, payload)
            if result.get('status') != 'done' or any(
                    p.get('error') for p in result.get('prices', [])):
                raise RuntimeError('source response unavailable')
            return on_ready(result) if on_ready is not None else result
        except Exception:
            pause.write_text('manual review required\n')
            self.health = {**self.health, 'ok': False, 'reason': 'request_paused',
                           'checked_at': time.time()}
            raise

    def execute_query(self, template: str, payload: dict, *, on_ready=None):
        code = render_query(template, payload)
        # 报价已超时的会话直接进入一次恢复，避免在同一会话再空等约 20 秒。
        price_query = template == 'prices.js'
        for generation in range(1 if (getattr(self, 'on_demand', False) is True) else 2):
            try:
                self.phone.connect()
                if self.script is None or self.phone.identity(self.identity['pid']) != self.identity:
                    self.recover()
                for attempt in range(1 if price_query or (getattr(self, 'on_demand', False) is True) else 2):
                    self.phone.unfreeze(self.identity['pid'])
                    rpc(lambda: self.script.exports_sync.lifecycle('resume'))
                    result = rpc(lambda: self.script.exports_sync.query(code))
                    if result.get('status') == 'done':
                        if on_ready is not None:
                            return on_ready(result)
                        return result
                    if result.get('status') != 'timeout':
                        raise ValueError('source response unavailable')
                    logging.warning('query timeout attempt=%d stage=%s generation=%d price=%s',
                                    attempt + 1, result.get('stage', 'unknown'), generation, price_query)
                raise RuntimeError('query timeout')
            except ValueError:
                raise
            except Exception as error:
                logging.warning('phone query failed: %s', type(error).__name__)
                self.drop()
                if generation:
                    raise RuntimeError('phone unavailable') from None
            finally:
                self.pause_background()
        raise RuntimeError('phone unavailable')

    def versions(self, name_jp, *, game_sub_key="ocg"):
        entries, seen = [], set()
        last_page = None
        for page in range(1, 301):
            data = self.query('search.js', {'name_jp': name_jp, 'page': page, 'game_sub_key': game_sub_key})
            if page == 1:
                last_page = int(data['last_page'])
            if not 1 <= last_page <= 300:
                raise SourceValidationError('too_many_versions')
            if int(data['last_page']) != last_page or data.get('current_page', page) != page:
                raise SourceValidationError('pagination_changed')
            for item in data['entries']:
                if item['id'] not in seen:
                    entries.append(item)
                    seen.add(item['id'])
            if page >= int(data['last_page']):
                return {'versions': entries}
        raise SourceValidationError('too_many_versions')

    def record_price_result(self, valid, generation):
        """收到完整实价后才能恢复健康。连接切换前的结果不能覆盖新状态。"""
        with self.health_guard:
            if generation != getattr(self, '_transport_generation', None):
                return
            previous = self.health
            if not (getattr(self, 'on_demand', False) is True) and not previous.get('ok') and previous.get('reason') not in ('price', 'recovering'):
                return
            stamp = time.time()
            if valid:
                self.health = {**previous, 'ok': True, 'reason': 'ready', 'checked_at': stamp,
                               'price_checked_at': stamp}
            else:
                self.health = {**previous, 'ok': False, 'reason': 'price', 'checked_at': stamp}

    def prices(self, ids, *, game_sub_key="ocg"):
        prices = []
        generation = getattr(self, '_transport_generation', None)
        for offset in range(0, len(ids), 5):
            batch = ids[offset:offset+5]
            try:
                result = self.query('prices.js', {'version_ids': batch, 'game_sub_key': game_sub_key})
                if len(result['prices']) != len(batch) or {p['id'] for p in result['prices']} != set(batch):
                    raise ValueError('version mismatch')
                prices.extend(result['prices'])
            except Exception:
                prices.extend({'id': i, 'error': True} for i in batch)
        if ids and game_sub_key == 'ocg':
            self.record_price_result(
                all(not p.get('error') and 'min_price' in p and 'market_price' in p for p in prices),
                generation)
        return {'prices': prices}

    def product_for_version(self, version_id):
        data = self.query('product-for-version.js', {'version_id': version_id})
        return {'product': data['product'], 'object_type': data.get('object_type', 'card')}

    def card_detail(self, card_id):
        card = self.query('card-detail.js', {'card_id': card_id}).get('card')
        if (not isinstance(card, dict) or type(card.get('id')) is not int or card['id'] != card_id
                or not all(isinstance(card.get(k), str) for k in ('name_cn', 'name_jp', 'type'))):
            raise SourceValidationError('invalid_card_identity')
        result = {k: card[k] for k in ('id', 'name_cn', 'name_jp', 'type')}
        for key in ('desc', 'pendulum_desc'):
            if key in card:
                if not isinstance(card[key], str):
                    raise SourceValidationError('invalid_card_text')
                result[key] = card[key]
        return {'card': result}

    def card_versions(self, card_id, *, game_sub_key="ocg"):
        data = self.query('card-versions.js', {'card_id': card_id, 'game_sub_key': game_sub_key})
        if data.get('complete') is not True or data.get('card_id') != card_id or not isinstance(data.get('versions'), list) or (not data['versions'] and game_sub_key != 'sc'):
            raise SourceValidationError('incomplete_card_versions')
        return {key: data[key] for key in ('complete', 'card_id', 'versions', 'name_jp', 'game_sub_key') if key in data}

    def products(self, keyword):
        return {'products': self.query('products.js', {'keyword': keyword})['products']}

    def product_versions(self, pack_id):
        entries, seen = [], set()
        product = None
        total = last_page = None
        for page in range(1, 301):
            data = self.query('product-search.js', {'pack_id': pack_id, 'page': page})
            if page == 1:
                product, total, last_page = data['product'], data['total'], data['last_page']
                if not product or product['id'] != pack_id or not 1 <= last_page <= 300:
                    raise SourceValidationError('invalid_product')
            if data['current_page'] != page or data['total'] != total or data['last_page'] != last_page:
                raise SourceValidationError('product_pagination_changed')
            for item in data['entries']:
                if item['id'] in seen:
                    raise SourceValidationError('duplicate_product_version')
                seen.add(item['id'])
                entries.append({**item, 'pack': product})
            if page >= last_page:
                # 商品详情计数与列表并非同一口径，仅作诊断参考；total 还可能包含原盒。
                reported = product.get('version_count')
                cards = [item for item in entries if item.get('object_type') == 'card']
                if not cards:
                    raise SourceValidationError('incomplete_product')
                # 卡片详情只给出一个主商品，无法验证共用版本；改用独立商品详情的样本。
                references = set(product.get('sample_version_ids', []))
                if not references or len(references & seen) < min(3, len(cards), len(references)):
                    raise SourceValidationError('product_filter_ignored')
                mismatch = type(reported) is not int or reported != len(cards)
                if mismatch:
                    logging.warning('product count reference differs pack_id=%d reported=%s actual=%d',
                                    pack_id, reported if type(reported) is int else 'unknown', len(cards))
                return {'product': product, 'versions': entries, 'reported_total': total,
                        'card_count': len(cards), 'count_mismatch': mismatch}
        raise SourceValidationError('too_many_product_versions')

    def close(self):
        try:
            self.maintain_display('stop')
            self.drop()
        finally:
            self.phone.close()

    def listings(self, version_id, pages, *, prefetch=False):
        result = self.query('market.js', {'card_version_id': version_id, 'pages': pages, 'prefetch': prefetch})
        data = {'pages': result['pages']}
        if prefetch:
            data['prefetched_pages'] = result.get('prefetched_pages', [])
            data['prefetched_sellers'] = result.get('prefetched_sellers', [])
        return data

    def background_listings(self, version, waiting):
        # 同一版本复用已恢复的手机会话，每批结束后先检查普通用户队列。
        def read(payload):
            code = render_query('market.js', {**payload, 'optional_batch': True})
            data = rpc(lambda: self.script.exports_sync.query(code))
            if data.get('status') != 'done':
                raise EndPrefetch
            return data

        return self.query('market.js', {'card_version_id': version.id, 'pages': [1]},
                          on_ready=lambda first: collect_market(version, first, read, waiting, self.scan_progress))

    def supplemental_batch(self, version_id, *, pages=None, sellers=None):
        """让路或过滤品相后的补查同样是实查，缺项或不匹配的响应不续期。"""
        if pages is not None:
            result = self.listings(version_id, pages)
            rows = result['pages']
            valid = (len(rows) == len(pages) and {p['current_page'] for p in rows} == set(pages)
                     and all(1 <= p['current_page'] <= int(p['last_page']) <= 100
                             and int(p['total']) >= len(p['entries'])
                             and all(int(e['card_version_id']) == version_id
                                     for e in [*p['entries'], *p.get('pinned_entries', [])]) for p in rows))
        else:
            result = self.listing_details(version_id, sellers)
            rows = result['sellers']
            valid = (len(rows) == len(sellers) and {s['seller_id'] for s in rows} == set(sellers)
                     and all(s.get('number') and s.get('rarity') and s.get('card_id')
                             and isinstance(s.get('products'), list) for s in rows))
        if valid:
            self.scan_progress()
        return result

    def listing_details(self, version_id, seller_ids):
        result = self.query('market.js', {'card_version_id': version_id, 'seller_ids': seller_ids})
        return {'sellers': result['sellers']}


def create_server(worker, token, port):
    queue = PhoneQueue(worker.lock)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body):
            raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.respond(401, {'error': 'unauthorized'})
            elif self.path == '/v1/health':
                # 读取快照，不争用手机锁，也不触发查价或恢复。
                health = dict(worker.health)
                if getattr(worker, 'on_demand', False) is True:
                    health['mode'] = 'on_demand'
                    if (worker.directory / 'request-paused').exists():
                        health.update(ok=False, reason='request_paused', checked_at=time.time())
                self.respond(200, health)
            else:
                self.respond(404, {'error': 'not_found'})

        def do_POST(self):
            if not hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token):
                self.respond(401, {'error': 'unauthorized'})
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 8192:
                    raise ValueError('invalid body')
                self.connection.settimeout(5)
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError('invalid body')
                background = payload.get('background', False)
                idle_probe = payload.get('idle_probe', False)
                if type(idle_probe) is not bool or (idle_probe and self.path != '/v1/prices'):
                    raise ValueError('invalid probe')
                if type(background) is not bool or (background and self.path not in ('/v1/listings', '/v1/listing-details')):
                    raise ValueError('invalid priority')
                partition = payload.get('game_sub_key', 'ocg')
                if partition not in ('ocg', 'sc'):
                    raise ValueError('invalid game partition')
                options = {'game_sub_key': partition} if partition != 'ocg' else {}
                if (getattr(worker, 'on_demand', False) is True) and (
                        background or idle_probe or self.path not in {
                            '/v1/versions', '/v1/card-versions', '/v1/prices'}):
                    self.respond(503, {'error': 'on_demand_only'})
                    return
                if self.path == '/v1/versions':
                    name = payload['name_jp']
                    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 160:
                        raise ValueError('invalid name')
                    operation = lambda: worker.versions(name.strip(), **options)
                elif self.path == '/v1/product-versions':
                    pack_id = payload['pack_id']
                    if type(pack_id) is not int or not 0 < pack_id < 2**53:
                        raise ValueError('invalid pack')
                    operation = lambda: worker.product_versions(pack_id)
                elif self.path == '/v1/product-for-version':
                    version_id = payload['version_id']
                    if type(version_id) is not int or not 0 < version_id < 2**53:
                        raise ValueError('invalid version')
                    operation = lambda: worker.product_for_version(version_id)
                elif self.path == '/v1/card-detail':
                    card_id = payload['card_id']
                    if type(card_id) is not int or not 0 < card_id < 2**53:
                        raise ValueError('invalid card')
                    operation = lambda: worker.card_detail(card_id)
                elif self.path == '/v1/card-versions':
                    card_id = payload['card_id']
                    if type(card_id) is not int or not 0 < card_id < 2**53:
                        raise ValueError('invalid card')
                    operation = lambda: worker.card_versions(card_id, **options)
                elif self.path == '/v1/products':
                    keyword = payload.get('keyword', '')
                    if not isinstance(keyword, str) or len(keyword) > 160:
                        raise ValueError('invalid keyword')
                    operation = lambda: worker.products(keyword.strip())
                elif self.path == '/v1/prices':
                    ids = payload['version_ids']
                    if not isinstance(ids, list) or not 1 <= len(ids) <= 20 or len(set(ids)) != len(ids) or not all(type(i) is int and 0 < i < 2**53 for i in ids):
                        raise ValueError('invalid IDs')
                    operation = lambda: worker.prices(ids, **options)
                elif self.path == '/v1/listings':
                    version_id, pages = payload['card_version_id'], payload['pages']
                    if type(version_id) is not int or not 0 < version_id < 2**53:
                        raise ValueError('invalid version')
                    if not isinstance(pages, list) or not 1 <= len(pages) <= 5 or not all(type(p) is int and 1 <= p <= 100 for p in pages) or len(set(pages)) != len(pages):
                        raise ValueError('invalid pages')
                    prefetch = payload.get('prefetch', False)
                    if type(prefetch) is not bool or (prefetch and pages != [1]):
                        raise ValueError('invalid prefetch')
                    if background and prefetch:
                        number, rarity = payload['number'], payload['rarity']
                        card_id = payload['card_id']
                        if (not all(isinstance(v, str) and 1 <= len(v) <= 100 for v in (number, rarity))
                                or type(card_id) is not int or not 0 < card_id < 2**53):
                            raise ValueError('invalid version identity')
                        version = CardVersion(version_id, number, rarity, card_id=card_id)
                        # 查价端超时或取消后，不继续独占手机遍历卖家。
                        def stop_scan():
                            if queue.waiting():
                                return True
                            ready, _, _ = select.select([self.connection], [], [], 0)
                            return bool(ready) and not self.connection.recv(1, socket.MSG_PEEK)
                        operation = lambda: worker.background_listings(version, stop_scan)
                    elif background:
                        operation = lambda: worker.supplemental_batch(version_id, pages=pages)
                    else:
                        operation = lambda: worker.listings(version_id, pages, prefetch=prefetch)
                elif self.path == '/v1/listing-details':
                    version_id, sellers = payload['card_version_id'], payload['seller_ids']
                    if type(version_id) is not int or not 0 < version_id < 2**53:
                        raise ValueError('invalid version')
                    if not isinstance(sellers, list) or not 1 <= len(sellers) <= 5 or not all(type(s) is int and 0 < s < 2**53 for s in sellers) or len(set(sellers)) != len(sellers):
                        raise ValueError('invalid sellers')
                    if background:
                        operation = lambda: worker.supplemental_batch(version_id, sellers=sellers)
                    else:
                        operation = lambda: worker.listing_details(version_id, sellers)
                else:
                    self.respond(404, {'error': 'not_found'})
                    return
            except (KeyError, TypeError, ValueError, TimeoutError):
                self.respond(400, {'error': 'invalid_request'})
                return
            if idle_probe:
                # 独立可用率采样不排进普通用户队列，也不能打断一个版本的连续扫描。
                if queue.waiting() or not worker.lock.acquire(blocking=False):
                    self.respond(200, {'deferred': 'busy'})
                    return
                if worker.scan_recent():
                    worker.lock.release()
                    self.respond(200, {'deferred': 'scan'})
                    return
            # 实时查价可以等当前手机恢复结束。后台与其他请求保持原有等待上限。
            elif not queue.acquire(background, timeout=PRICE_QUEUE_TIMEOUT if self.path == '/v1/prices' else 10):
                self.respond(503, {'error': 'busy'})
                return
            try:
                worker.operation_started = time.monotonic()
                self.respond(200, operation())
            except SourceValidationError as error:
                logging.warning('catalog validation failed: %s', str(error))
                self.respond(422, {'error': str(error)})
            except Exception as error:
                logging.warning('request failed: %s', type(error).__name__)
                self.respond(503, {'error': 'unavailable'})
            finally:
                worker.operation_started = None
                worker.lock.release()

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    import fcntl
    directory = Path(os.environ['JHS_STATE_DIR'])
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        token = os.environ['JHS_ACCESS_TOKEN']
        if len(token) < 32:
            raise RuntimeError('bridge token too short')
        worker = Worker()
        server = create_server(worker, token, int(os.getenv('JHS_HTTP_PORT', '8791')))
        maintenance_stop = threading.Event()
        maintenance = threading.Thread(target=worker.maintain_session, args=(maintenance_stop,),
                                       name='jhs-session-check', daemon=True)
        watchdog = threading.Thread(target=supervise, args=(worker, maintenance_stop),
                                    name='jhs-watchdog', daemon=True)
        def stop(*unused):
            maintenance_stop.set()
            threading.Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            notify_systemd('READY=1')
            watchdog.start()
            logging.info('bridge preparing phone context')
            if not (getattr(worker, 'on_demand', False) is True):
                worker.warmup()
                worker.update_health(worker.check_session())
            worker.maintenance_progress = time.monotonic()
            maintenance.start()
            logging.info('bridge accepting requests on loopback')
            server.serve_forever()
        finally:
            maintenance_stop.set()
            server.server_close()
            if maintenance.ident is not None:
                maintenance.join()
            worker.close()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    main()
