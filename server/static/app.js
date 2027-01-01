/*
 * ESP32-S3 IMU 实时监控面板
 *
 * 定时轮询查询接口：
 *   GET /api/v1/devices                    -> 设备下拉
 *   GET /api/v1/latest?device_id=..        -> 选中设备的最新数据
 *   GET /api/v1/latest?device_id=..&trigger=manual|periodic  -> 对照区各取一类批次
 *   GET /api/v1/window?device_id=..&seconds=30               -> 波形与三维轨迹
 *   GET /api/v1/tasks?device_id=..&limit=20                  -> 任务历史
 *   GET /api/v1/control?device_id=..                         -> 周期上报暂停状态
 *   GET /api/v1/photos?device_id=..&limit=12&offset=..    -> 照片画廊（分页加载）
 *   GET /api/v1/photos/{id}                                  -> 照片 JPEG 原图
 *   GET /api/v1/live?device_id=..                            -> 直播状态（板端长按 Button A 推流）
 *   GET /api/v1/live/frame?device_id=..&seq=..               -> 直播最新一帧 JPEG（内存态）
 * 能力：设备下拉选择、最新数据展示、无数据/无设备提示、更新状态（更新中/未更新）、
 *      按需采集任务（参数表单 → 创建 → 跟踪 → 时间戳/upload_id 回显 → 无回执提示）、
 *      实时拍照（拍一张照片 → kind=camera 任务 → 板端单帧 JPEG 上传 → 画廊缩略图/
 *      原图/逐张删除）、
 *      摄像头实时画面（板端长按 Button A 推流 → POST /api/v1/live → 本页独立 250 ms
 *      节拍按 seq 轮询最新一帧 <img>，约 2-4 fps；超时无新帧自动显示「未推流」）、
 *      周期上报控制（暂停 N 秒 / 提前恢复 → kind=pause|resume 任务 → 板端 applied 生效）、
 *      手动批次与周期批次对照、三维姿态视图。
 */

'use strict';

const POLL_MS = 800;           // 轮询周期（原 2000，压到 800ms 提升实时感）
const STALE_S = 30;            // 超过该秒数视为「未更新」（与服务端 / 保持一致）
const NUM = 5;                 // 展示头部/尾部样本条数
const CHART_WINDOW_S = 30;     // 波形窗口秒数（与 /api/v1/window?seconds= 一致）
const CHART_AXES = ['ax', 'ay', 'az'];
const CHART_COLORS = { ax: '#cf222e', ay: '#1a7f37', az: '#2563eb' };
/* 照片画廊：每页拉最近 PHOTO_LIMIT 张（GET /api/v1/photos?limit=），
   点「加载更多」按页放大 limit 向前翻看更早照片，上限与接口 limit 上限一致 */
const PHOTO_LIMIT = 12;
const PHOTO_MAX_SHOWN = 200;
const VISION_BADGE_MAX = 200;   // 与 GET /api/v1/vision/results 的 limit 上限一致
/* 远程抓拍默认值（第 13 周）：服务端允许 timeout_s 5-600，但板端 3 s 才轮询一次，
   5 s 会还没领到就 timeout，所以页面下限收到 30 s。保留期留空 = 跟随全局策略。 */
const CAPTURE_DEFAULT_TTL_S = 120;
const CAPTURE_MIN_TTL_S = 30;
const CAPTURE_MAX_TTL_S = 600;
/* 定时轮拍（第 13 周 P2）：服务端按间隔替本设备建 camera 任务，固件不参与。
   与手动单拍用不同 source（web_timer），两条队列互不顶掉。
   范围与服务端校验保持一致；间隔用分钟（服务端存秒）。 */
const TIMER_MIN_INTERVAL_MIN = 1;
const TIMER_MAX_INTERVAL_MIN = 1440;
const TIMER_MIN_BATCH = 1;
const TIMER_MAX_BATCH = 1000;
/* 视觉推理结果：一次拉最近 N 条（GET /api/v1/vision/results?limit=），
   与画廊共用 photo_id 对齐，所以上限不小于 PHOTO_LIMIT 才能给每张缩略图都配上角标 */
const VISION_LIMIT = 50;
/* 摄像头实时画面（直播）：板端长按 Button A 推流，服务端只在内存里保留最新一帧。
   本页用**独立节拍**（liveTickLoop）轮询 GET /api/v1/live：新帧一到就尽快换
   <img src>，不再被 800 ms 的主轮询拖带（板端约 250 ms/帧，见 main.c
   LIVE_FRAME_INTERVAL_MS，摄像头移动时这一条决定了画面跟手程度）。
   LIVE_POLL_MIN_MS 是两次取图的最小间隔，防止图片请求堆积。 */
const LIVE_POLL_MIN_MS = 250;
const LIVE_TICK_MS = 250;       // 推流中：独立节拍周期（与板端帧间隔对齐）
const LIVE_IDLE_TICK_MS = 1000; // 未推流：退到 1 s，避免空转时白白高频打 /api/v1/live

/* 闭环事件（板端按键触发）：这些常量必须和上面的常量放在一起。
   注意 poll() 在本文件靠前的位置（约 570 行）就被立刻调用了一次，而事件相关的
   函数体在后面——const 有暂时性死区，如果把这些常量留在后面的小节里，
   首轮 poll() 里的 refreshEvents() 会直接抛 "Cannot access before initialization"。 */
const EVENT_LIMIT = 8;
const EVENT_ACTION_CN = { accept: '回应', cancel: '取消', confirm: '确认完成' };
const EVENT_BY_CN = { device: '板端按键', web: '网页' };

/* 第 9 周：视觉主动询问。与 EVENT_LIMIT 同理必须放在文件靠上处 —— 深链直达
   「视觉」tab 时首轮 poll() 就会调 refreshVision()，常量留在后面会命中 TDZ。
   询问就是一条 kind=vision_* 的 event，所以响应仍走 /events/respond，
   只是三个动作的话术换成「受理 / 忽略 / 确认并重拍」。 */
const VISION_ASK_LIMIT = 8;
const VISION_ASK_ACTION_CN = { accept: '受理', cancel: '忽略', confirm: '确认并重拍' };

/* 第 9 周补：视觉询问的「全局信号」。上面那些常量只在视觉分区里用，这一组是
   跨分区的 —— 人停在实时数据/事件闭环时，也得知道板端正在等他回答。
   为什么是 3 s 而不是跟着 800 ms 主轮询：这条接口要跑惰性过期 + JOIN photos，
   比 /devices 重得多；而「有没有人等我」这件事，晚 2 秒知道没有区别。
   关闭语音播报是刻意选择：答辩现场突然出声比「看不见」更糟，要开有显式入口。 */
const INQUIRY_SIGNAL_MS = 3000;
const INQUIRY_LABEL_CN = { clear: '画面可用', blocked: '镜头被遮挡', degraded: '画面不可用' };
const INQUIRY_SIGNAL = {
  at: 0,          // 上次查询时刻（ms），节流用
  pending: 0,     // 未处理条数（服务端全量 COUNT，不是 limit 截断后的长度）
  top: null,      // 最新一条 status=pending 的询问
  dismissed: '',  // 被 × 收起的 request_id：只影响横幅，角标照旧
  spoken: '',     // 已播报过的 request_id，避免每 3 s 重念一遍
  speak: false,   // 语音播报开关（默认关）
  voice: '',      // 选中的中文 voice 名，空 = 系统没装中文语音包
};

/* 第 10 周：多源状态。同样必须放在文件靠上处 —— 深链直达「多源状态」tab 时
   首轮 poll() 就会调 refreshSources()，常量留在后面会命中 TDZ。 */
const OBS_HISTORY_LIMIT = 12;
const SOURCE_STATE_ORDER = ['ok', 'no_fix', 'stale', 'failed', 'never'];

/* 第 11 周：交互上下文。同样必须靠上 —— 深链 #tab=context 时首轮 poll() 就会调
   refreshContext()。冲突样例只取最近 10 条：留档接口本身能翻到 200 条，
   页面不是排障终端，没必要一次画满。 */
const CTX_CONFLICT_LIMIT = 10;

/* 第 12 周：主动提醒与用户纠错。同样必须靠上 —— 深链 #tab=reminders 时首轮 poll()
   就会调 refreshReminders()。四个动作按钮的话术刻意写短（表格里已有完整规则），
   完整中文由接口的 actions / action_cn 给，避免两处文案各说一套。 */
const RM_QUEUE_LIMIT = 8;
const RM_VERSION_LIMIT = 10;
const RM_FEEDBACK_LIMIT = 10;
const RM_QUEUE_ACTIONS = ['confirm', 'correct', 'ignore', 'later'];
const RM_BTN_CN = { confirm: '确认', correct: '纠正', ignore: '忽略', later: '稍后' };
const RM_LABEL_CN = { clear: '画面可用', blocked: '镜头被遮挡', degraded: '画面不可用' };

/* 第 14 周：离线与补传。同理靠上 —— 深链 #tab=sync 时首轮 poll() 就会调
   refreshSync()。注入模式顺序固定，与 /api/v1/sync/policy 的 mode_cn 对照。 */
const SYNC_MSG_LIMIT = 20;
const SYNC_INJECT_MODE_ORDER = ['offline', 'reject503', 'rate429',
                                'queue_full_hint', 'switching_notice'];
const SYNC_CLEAR_REASON_CN = { superseded: '被新注入顶替', manual: '手动清除' };

const el = (id) => document.getElementById(id);
const $ = {
  deviceSel: el('deviceSel'),
  refreshBtn: el('refreshBtn'),
  captureBtn: el('captureBtn'),
  pauseInput: el('pauseInput'),
  pauseBtn: el('pauseBtn'),
  resumeBtn: el('resumeBtn'),
  sourceSel: el('sourceSel'),
  countInput: el('countInput'),
  rateInput: el('rateInput'),
  timeoutInput: el('timeoutInput'),
  lastPoll: el('lastPoll'),
  noDeviceMsg: el('noDeviceMsg'),
  statusBar: el('statusBar'),
  noDataMsg: el('noDataMsg'),
  dataCard: el('dataCard'),
  cardTitle: el('cardTitle'),
  stateBadge: el('stateBadge'),
  vDevice: el('vDevice'),
  vSourceUnit: el('vSourceUnit'),
  vCount: el('vCount'),
  vTsMs: el('vTsMs'),
  vReceived: el('vReceived'),
  vIp: el('vIp'),
  vTrigger: el('vTrigger'),
  vRequestId: el('vRequestId'),
  tbHead: el('tbHead'),
  tbTail: el('tbTail'),
  chart: el('chart'),
  chartWin: el('chartWin'),
  chartUnit: el('chartUnit'),
  chartCount: el('chartCount'),
  taskBadge: el('taskBadge'),
  taskRid: el('taskRid'),
  taskStatus: el('taskStatus'),
  taskSpec: el('taskSpec'),
  taskExpires: el('taskExpires'),
  taskDispatched: el('taskDispatched'),
  taskAcked: el('taskAcked'),
  taskCompleted: el('taskCompleted'),
  taskUploadId: el('taskUploadId'),
  taskDispatchHint: el('taskDispatchHint'),
  taskAckHint: el('taskAckHint'),
  taskHistoryBody: el('taskHistoryBody'),
  taskHistoryInfo: el('taskHistoryInfo'),
  ctrlBadge: el('ctrlBadge'),
  ctrlState: el('ctrlState'),
  ctrlRemaining: el('ctrlRemaining'),
  ctrlUntil: el('ctrlUntil'),
  ctrlRid: el('ctrlRid'),
  ctrlUpdated: el('ctrlUpdated'),
  cmpBody: el('cmpBody'),
  cmpInfo: el('cmpInfo'),
  scene3d: el('scene3d'),
  sceneInfo: el('sceneInfo'),
  sceneWin: el('sceneWin'),
  autoRotate: el('autoRotate'),
  resetView: el('resetView'),
  photoBtn: el('photoBtn'),
  previewBtn: el('previewBtn'),
  captureTtl: el('captureTtl'),
  captureRetention: el('captureRetention'),
  captureRetentionGlobal: el('captureRetentionGlobal'),
  captureConsoleBadge: el('captureConsoleBadge'),
  captureConsoleInfo: el('captureConsoleInfo'),
  timerInterval: el('timerInterval'),
  timerBatch: el('timerBatch'),
  timerRetention: el('timerRetention'),
  timerStartBtn: el('timerStartBtn'),
  timerStopBtn: el('timerStopBtn'),
  timerBadge: el('timerBadge'),
  timerInfo: el('timerInfo'),
  timerStatus: el('timerStatus'),
  timerTtlHint: el('timerTtlHint'),
  photoBadge: el('photoBadge'),
  photoInfo: el('photoInfo'),
  photoStatus: el('photoStatus'),
  photoGrid: el('photoGrid'),
  photoMore: el('photoMore'),
  captureAuthBadge: el('captureAuthBadge'),
  captureAuthInfo: el('captureAuthInfo'),
  captureToken: el('captureToken'),
  captureTokenSave: el('captureTokenSave'),
  captureTokenClear: el('captureTokenClear'),
  captureTokenHint: el('captureTokenHint'),
  captureAuditBody: el('captureAuditBody'),
  liveBadge: el('liveBadge'),
  liveInfo: el('liveInfo'),
  liveMeta: el('liveMeta'),
  liveImg: el('liveImg'),
  liveOff: el('liveOff'),
  liveTimeoutS: el('liveTimeoutS'),
  eventBadge: el('eventBadge'),
  eventRid: el('eventRid'),
  eventStatus: el('eventStatus'),
  eventSource: el('eventSource'),
  eventDeviceTs: el('eventDeviceTs'),
  eventCreated: el('eventCreated'),
  eventResponded: el('eventResponded'),
  eventTtl: el('eventTtl'),
  eventAcceptBtn: el('eventAcceptBtn'),
  eventCancelBtn: el('eventCancelBtn'),
  eventConfirmBtn: el('eventConfirmBtn'),
  eventStatusLine: el('eventStatusLine'),
  eventHistoryBody: el('eventHistoryBody'),
  histTrigger: el('histTrigger'),
  histLimit: el('histLimit'),
  histPrevBtn: el('histPrevBtn'),
  histNextBtn: el('histNextBtn'),
  histRefreshBtn: el('histRefreshBtn'),
  histInfo: el('histInfo'),
  histBadge: el('histBadge'),
  histBody: el('histBody'),
  histDetailCard: el('histDetailCard'),
  histDetailTitle: el('histDetailTitle'),
  histDetailGrid: el('histDetailGrid'),
  histCsvBtn: el('histCsvBtn'),
  histCloseBtn: el('histCloseBtn'),
  histChart: el('histChart'),
  histChartUnit: el('histChartUnit'),
  histChartCount: el('histChartCount'),
  histSamplePrevBtn: el('histSamplePrevBtn'),
  histSampleNextBtn: el('histSampleNextBtn'),
  histSampleInfo: el('histSampleInfo'),
  histSampleBody: el('histSampleBody'),
  voiceBadge: el('voiceBadge'),
  voiceStatus: el('voiceStatus'),
  voiceThread: el('voiceThread'),
  voiceInput: el('voiceInput'),
  voiceRecordBtn: el('voiceRecordBtn'),
  voiceSendBtn: el('voiceSendBtn'),
  voiceStopBtn: el('voiceStopBtn'),
  voiceClearBtn: el('voiceClearBtn'),
  voiceOptions: el('voiceOptions'),
  voiceStatusLine: el('voiceStatusLine'),
  voiceStage: el('voiceStage'),
  voiceRequestId: el('voiceRequestId'),
  voiceTaskRid: el('voiceTaskRid'),
  voiceLatency: el('voiceLatency'),
  voiceRecognizer: el('voiceRecognizer'),
  voiceMicPermission: el('voiceMicPermission'),
  voiceNluState: el('voiceNluState'),
  voiceSpeechState: el('voiceSpeechState'),
  voiceMicTestBtn: el('voiceMicTestBtn'),
  voiceAutoSpeak: el('voiceAutoSpeak'),
  voiceSpeakStopBtn: el('voiceSpeakStopBtn'),
  voiceSupport: el('voiceSupport'),
  voiceLogInfo: el('voiceLogInfo'),
  voiceLogBody: el('voiceLogBody'),
  // 板端麦克风（ESP32-S3-EYE → 服务端离线识别）
  boardVoiceBadge: el('boardVoiceBadge'),
  boardVoiceHint: el('boardVoiceHint'),
  boardVoiceEngine: el('boardVoiceEngine'),
  boardVoiceRid: el('boardVoiceRid'),
  boardVoiceText: el('boardVoiceText'),
  boardVoiceMeta: el('boardVoiceMeta'),
  boardVoiceAudio: el('boardVoiceAudio'),
  boardVoiceFile: el('boardVoiceFile'),
  boardVoiceAutoSend: el('boardVoiceAutoSend'),
  boardVoiceRefresh: el('boardVoiceRefresh'),
  boardVoiceStatusLine: el('boardVoiceStatusLine'),
};

const state = { busy: false, devices: [], current: '', lastPoints: [], unit: '',
                eventRid: '', eventIsVision: false };

// 视觉结果页的状态放这里（而不是挨着它的渲染函数）：poll() 在 663 行就第一次跑，
// 深链直达「视觉」tab 时要在首轮轮询里补刷一次，那时代码还没走到文件后半段，
// 声明放在后面会命中 TDZ。device 用来判断「设备变了才需要重拉」。
const visionState = { filter: 'all', rows: [], summary: null, pendingId: null,
                      device: '', asks: [], askPolicy: null };

/* ------------------------------------------------------------------ *
 * 工具
 * ------------------------------------------------------------------ */

/* 非 fetch 资源（img.src / window.open / a.href / sendBeacon）的 URL 前缀。
   VPS 平台把页面挂在 /groups/<账号>/ 子路径下，只有 fetch 被 index.html 包了
   前缀重写；<img> 等由浏览器直接请求，丢了前缀就 404（破图 + alt 文本）。
   本地 /ui/ 或根路径部署前缀为空，行为不变。 */
const RES_BASE = (function () {
  const p = (typeof location !== 'undefined' && location.pathname) || '/';
  if (p === '/ui' || p.indexOf('/ui/') === 0) return '';
  const m = /^\/groups\/[^/]+(?:\/|$)/.exec(p);
  if (m) return m[0].replace(/\/+$/, '');
  return p.replace(/[^/]*$/, '').replace(/\/+$/, '');
})();

/** 给以 '/' 开头的站内资源路径补上部署前缀（外部 URL、相对路径原样返回） */
function resUrl(path) {
  if (typeof path !== 'string' || path.charAt(0) !== '/' || path.charAt(1) === '/') {
    return path;
  }
  return RES_BASE + path;
}

/** 容错 fetch：网络/非 2xx/解析失败都抛出带可读信息的 Error */
async function apiGet(path) {
  let res;
  try {
    res = await fetch(path, { cache: 'no-store', headers: captureAuthHeaders() });
  } catch (e) {
    throw new Error('无法连接服务器，请确认服务端已启动：' + path);
  }
  if (!res.ok) {
    throw new Error('接口返回 ' + res.status + '：' + path);
  }
  let data;
  try {
    data = await res.json();
  } catch (e) {
    throw new Error('响应不是合法 JSON：' + path);
  }
  return data;
}

/** 容错 POST JSON：网络/非 2xx 都抛出带可读信息的 Error（优先用服务端 error 字段） */
async function apiPost(path, body) {
  let res;
  try {
    res = await fetch(path, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' },
                             captureAuthHeaders()),
      body: JSON.stringify(body || {}),
      cache: 'no-store',
    });
  } catch (e) {
    throw new Error('无法连接服务器，请确认服务端已启动：' + path);
  }
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (!res.ok) {
    const msg = (data && data.error) ? data.error : ('接口返回 ' + res.status);
    const err = new Error(msg + '：' + path);
    err.status = res.status;
    throw err;
  }
  if (!data) throw new Error('响应不是合法 JSON：' + path);
  return data;
}

/** 容错 DELETE：网络/非 2xx 都抛出带可读信息的 Error（优先用服务端 error 字段） */
async function apiDelete(path) {
  let res;
  try {
    res = await fetch(path, { method: 'DELETE', cache: 'no-store',
                              headers: captureAuthHeaders() });
  } catch (e) {
    throw new Error('无法连接服务器，请确认服务端已启动：' + path);
  }
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (!res.ok) {
    const msg = (data && data.error) ? data.error : ('接口返回 ' + res.status);
    const err = new Error(msg + '：' + path);
    err.status = res.status;
    throw err;
  }
  return data || { ok: true };
}

function fmtTsMs(tsMs) {
  if (tsMs === null || tsMs === undefined) return '—';
  const d = new Date(tsMs);
  if (isNaN(d.getTime())) return String(tsMs);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
         `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fmtNum(v) {
  return (v === null || v === undefined || isNaN(v)) ? '—' : Number(v).toFixed(4);
}

/* ------------------------------------------------------------------ *
 * 渲染
 * ------------------------------------------------------------------ */

function renderBadge(stateCode, text) {
  return `<span id="stateBadge" class="badge ${stateCode}">${text}</span>`;
}

/** 依据服务端接收时间距当前的秒数判定 更新中/未更新；无法判定则 NO_DATA */
function judgeAge(receivedAt) {
  if (receivedAt === null || receivedAt === undefined) return null; // 未知
  const now = Date.now() / 1000;
  const age = Math.max(0, now - receivedAt);
  return { age, fresh: age <= STALE_S };
}

function renderStatus(msg, kind) {
  if (kind === 'hidden') {
    $.statusBar.classList.add('hidden');
    return;
  }
  $.statusBar.classList.remove('hidden');
  $.statusBar.innerHTML =
    `<div class="card"><span class="${kind === 'error' ? 'err-msg' : ''}">${msg}</span></div>`;
}

function renderSamples(tbody, rows) {
  tbody.innerHTML = '';
  if (!rows || rows.length === 0) {
    tbody.innerHTML = '<tr><td colspan="4">—</td></tr>';
    return;
  }
  const frag = document.createDocumentFragment();
  for (const s of rows) {
    const tr = document.createElement('tr');
    tr.innerHTML =
      `<td>${s.t_ms}</td><td>${fmtNum(s.ax)}</td>` +
      `<td>${fmtNum(s.ay)}</td><td>${fmtNum(s.az)}</td>`;
    frag.appendChild(tr);
  }
  tbody.appendChild(frag);
}

function showNoData(hasDevices) {
  $.noDeviceMsg.classList.toggle('hidden', hasDevices);
  $.noDataMsg.classList.toggle('hidden', !hasDevices);
  $.dataCard.classList.add('hidden');
  state.lastPoints = [];      // 无数据时清空波形，避免残留上一设备的曲线
  drawChart([]);
}

function renderLatest(data) {
  if (!data || !data.found) {
    // 设备列表里存在该设备，但尚无该设备的采样记录 -> NO DATA
    showNoData(state.devices.length > 0);
    return;
  }
  $.noDeviceMsg.classList.add('hidden');
  $.noDataMsg.classList.add('hidden');
  $.dataCard.classList.remove('hidden');

  const up = data.upload || {};
  const unit = up.unit || '';
  const source = up.source || '';
  const ip = up.ip || '';

  state.unit = unit;
  if ($.chartUnit) $.chartUnit.textContent = unit || 'm/s^2';

  $.vDevice.textContent = up.device_id || '—';
  $.vSourceUnit.textContent = (source || '—') + (unit ? ' (' + unit + ')' : '');
  $.vCount.textContent = (up.sample_count ?? '—') + ' 点';
  $.vTsMs.textContent = fmtTsMs(up.ts_ms) + '  (' + (up.ts_ms ?? '—') + ')';
  $.vReceived.textContent = up.received_at_str || fmtTsMs(up.received_at * 1000);
  $.vIp.textContent = ip || '—';

  const st = judgeAge(up.received_at);
  let badge = '';
  if (st === null) {
    badge = renderBadge('err', '无数据');
  } else if (st.fresh) {
    badge = renderBadge('ok', '更新中 · ' + st.age.toFixed(0) + 's 前');
  } else {
    badge = renderBadge('warn', '未更新 · ' + st.age.toFixed(0) + 's 前');
  }
  $.stateBadge.outerHTML = badge;
  $.stateBadge = el('stateBadge'); // 重新绑定（外层 HTML 已被替换）

  // 样本头/尾（最多 NUM 条）
  const head = (data.sample_head || []).slice(0, NUM);
  const tail = (data.sample_tail || []).slice(-NUM);
  renderSamples($.tbHead, head);
  renderSamples($.tbTail, tail);
}

/* ------------------------------------------------------------------ *
 *  实时波形（Canvas 2D，零第三方依赖）
 * ------------------------------------------------------------------ */

/** 按 devicePixelRatio 重置绘制缓冲区，保证高清屏不糊 */
function fitCanvas(cv, ctx) {
  const dpr = window.devicePixelRatio || 1;
  const cssW = cv.clientWidth || 900;
  const cssH = cv.clientHeight || 240;
  const bufW = Math.round(cssW * dpr);
  const bufH = Math.round(cssH * dpr);
  if (cv.width !== bufW || cv.height !== bufH) {
    cv.width = bufW;
    cv.height = bufH;
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { w: cssW, h: cssH };
}

function drawChartEmpty(ctx, w, h, box, text) {
  ctx.fillStyle = '#6b7280';
  ctx.font = '13px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, box.x + box.w / 2, box.y + box.h / 2);
}

/**
 * 画 ax/ay/az 三条滚动曲线。
 * points: [{t: 绝对 epoch ms, ax, ay, az}, ...]（按 t 升序）
 * X 轴为 [tEnd - spanS, tEnd] 的窗口，tEnd = 最后一个点的时间。
 *
 * opts（可选，全给默认值就是原来的「最近 30 s 实时波形」）：
 *   canvas   目标画布（默认 #chart）
 *   countEl  右上角「N 点」元素（默认 #chartCount）
 *   spanS    窗口秒数（默认 CHART_WINDOW_S = 30）
 *   tickS    X 轴刻度间隔秒数（默认 5）
 *   xLabel   (秒偏移) => 刻度文案，默认 "now" / "-5s" 这种
 * 「历史记录」里看单批数据时复用本函数（独立画布 + 按该批时长铺满 X 轴）。
 */
function drawChart(points, opts) {
  opts = opts || {};
  const cv = opts.canvas || $.chart;
  if (!cv || !cv.getContext) return;
  const countEl = (opts.countEl !== undefined) ? opts.countEl : $.chartCount;
  const spanS = opts.spanS || CHART_WINDOW_S;
  const tickS = opts.tickS || 5;
  const xLabel = opts.xLabel || ((s) => (s === 0 ? 'now' : '-' + s + 's'));
  const ctx = cv.getContext('2d');
  const { w, h } = fitCanvas(cv, ctx);
  ctx.clearRect(0, 0, w, h);

  const box = { x: 52, y: 14, w: w - 52 - 12, h: h - 14 - 24 };
  if (box.w <= 0 || box.h <= 0) return;

  // 绘图区背景 + 边框
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(box.x, box.y, box.w, box.h);
  ctx.strokeStyle = '#dfe3e8';
  ctx.lineWidth = 1;
  ctx.strokeRect(box.x + 0.5, box.y + 0.5, box.w - 1, box.h - 1);

  if (countEl) {
    countEl.textContent = (points ? points.length : 0) + ' 点';
  }

  if (!points || points.length === 0) {
    drawChartEmpty(ctx, w, h, box, '等待数据…（板端开始采集后自动出现波形）');
    return;
  }

  const spanMs = spanS * 1000;
  const tEnd = points[points.length - 1].t;
  const tStart = tEnd - spanMs;

  // Y 轴：只对窗口内可见点求幅值，避免历史极值压扁当前波形
  let maxAbs = 1;
  for (const p of points) {
    if (p.t < tStart) continue;
    for (const a of CHART_AXES) {
      const v = Math.abs(p[a]);
      if (isFinite(v) && v > maxAbs) maxAbs = v;
    }
  }
  const yMax = maxAbs * 1.1;
  const yMin = -yMax;

  const xOf = (t) => box.x + ((t - tStart) / spanMs) * box.w;
  const yOf = (v) => box.y + box.h - ((v - yMin) / (yMax - yMin)) * box.h;

  // 横向网格 + Y 刻度（5 等分，中间那条即 0 线，画深一点）
  ctx.font = '11px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'right';
  for (let i = 0; i <= 4; i++) {
    const v = yMin + ((yMax - yMin) * i) / 4;
    const y = yOf(v);
    ctx.strokeStyle = (i === 2) ? '#c8ccd2' : '#eef1f5';
    ctx.beginPath();
    ctx.moveTo(box.x, y + 0.5);
    ctx.lineTo(box.x + box.w, y + 0.5);
    ctx.stroke();
    ctx.fillStyle = '#6b7280';
    ctx.fillText(v.toFixed(1), box.x - 6, y);
  }

  // 纵向网格 + X 刻度（默认每 5 s 一格，最右为 now；单批视图按该批时长给刻度）
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  for (let s = 0; s <= spanS + 1e-9; s += tickS) {
    const x = xOf(tEnd - s * 1000);
    ctx.strokeStyle = '#eef1f5';
    ctx.beginPath();
    ctx.moveTo(x + 0.5, box.y);
    ctx.lineTo(x + 0.5, box.y + box.h);
    ctx.stroke();
    ctx.fillStyle = '#6b7280';
    ctx.fillText(xLabel(s), x, box.y + box.h + 6);
  }

  // 三条曲线（裁剪到绘图区，防止越界绘制）
  ctx.save();
  ctx.beginPath();
  ctx.rect(box.x, box.y, box.w, box.h);
  ctx.clip();
  ctx.lineJoin = 'round';
  for (const a of CHART_AXES) {
    ctx.strokeStyle = CHART_COLORS[a];
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    let started = false;
    for (const p of points) {
      if (p.t < tStart) continue;          // 窗口外的旧点跳过
      const v = p[a];
      if (!isFinite(v)) { started = false; continue; }
      const x = xOf(p.t);
      const y = yOf(v);
      if (!started) { ctx.moveTo(x, y); started = true; }
      else { ctx.lineTo(x, y); }
    }
    ctx.stroke();
  }
  ctx.restore();

  // 图例
  ctx.font = '11px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  let lx = box.x + 8;
  const ly = box.y + 10;
  for (const a of CHART_AXES) {
    ctx.strokeStyle = CHART_COLORS[a];
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(lx, ly);
    ctx.lineTo(lx + 16, ly);
    ctx.stroke();
    ctx.fillStyle = '#1f2933';
    ctx.fillText(a, lx + 20, ly);
    lx += 48;
  }
}

/* ------------------------------------------------------------------ *
 * 轮询主流程
 * ------------------------------------------------------------------ */

async function poll() {
  if (state.busy) return; // 上一次未完成则跳过本轮
  state.busy = true;
  $.refreshBtn.disabled = true;
  try {
    // 1) 设备列表
    let data;
    try {
      data = await apiGet('/api/v1/devices');
    } catch (e) {
      renderStatus('⚠ ' + e.message, 'error');
      showNoData(false);
      return;
    }
    renderStatus('', 'hidden'); // 清空状态条

    // 视觉主动询问的全局信号：与当前分区无关，任何 tab 都要能感知。
    // 内部 3 s 节流 + 自带 try/catch，且不 await —— 提示慢一拍不该拖住 800 ms 主轮询。
    refreshInquirySignal();

    const devs = (data && data.devices) || [];
    const ids = devs.map((d) => d.device_id);
    state.devices = ids;

    // 保留当前选择；若其已消失则回退第一个
    if (!(state.current && ids.includes(state.current))) {
      state.current = ids.length ? ids[0] : '';
    }
    rebuildSelect(devs);

    // 深链直达「视觉」tab（#tab=vision）时，首轮轮询还在等设备列表，那时的
    // refreshVision() 只能显示「请先选择设备」。设备到手后补刷一次；只在设备
    // 变化时触发，所以不会每 800 ms 打一遍 /vision/summary。
    if (activeTab === 'vision' && state.current && visionState.device !== state.current) {
      refreshVision();
    }

    // 同理：深链直达「多源状态」tab 时，设备到手后补刷一次（只在设备变化时触发）。
    if (activeTab === 'sources' && state.current && sourcesState.device !== state.current) {
      refreshSources();
    }

    // 同理：深链直达「交互上下文」tab 时，设备到手后补刷一次。
    if (activeTab === 'context' && state.current && contextState.device !== state.current) {
      refreshContext();
    }

    // 同理：深链直达「提醒与纠错」tab 时，设备到手后补刷一次并回填偏好表单。
    if (activeTab === 'reminders' && state.current
        && remindersState.device !== state.current) {
      refreshReminders({ syncForm: true });
    }

    // 同理：深链直达「离线与补传」tab 时，设备到手后补刷一次。
    if (activeTab === 'sync' && state.current && syncState.device !== state.current) {
      refreshSync();
    }

    // 3') 摄像头实时画面：主轮询里也顺手试一次（内部有 LIVE_POLL_MIN_MS 最小
    //     间隔 + busy 保护，与下面的独立定时器重复调用无副作用，还顺带覆盖了
    //     切设备 / 点「刷新」后的即时反应）。真正的高频取图由文件末尾的
    //     setInterval(refreshLive, LIVE_TICK_MS) 负责。不 await —— 图片/状态请求
    //     再慢也不该拖住 800 ms 的主轮询和数据面板。
    refreshLive();

    // 3'') 闭环事件：板端按键触发的事件要"立刻"在页面上看到，
    //      所以放在主轮询里（不 await 会漏掉首轮的卡片渲染，这里 await 一次
    //      轻量 JSON；侧栏/历史仍走节流，避免每 800 ms 重画表格）。
    await refreshEvents(false);

    if (!ids.length) {
      showNoData(false);
      return;
    }
    if (!state.current) return;

    // 2) 最新数据
    const path = '/api/v1/latest?device_id=' + encodeURIComponent(state.current);
    const latest = await apiGet(path);
    renderLatest(latest);
    renderTrace(latest);

    // 3) 实时波形：跨批次取连续样本（失败不影响上方数据卡片）
    const winPath = '/api/v1/window?device_id=' +
                    encodeURIComponent(state.current) +
                    '&seconds=' + CHART_WINDOW_S;
    try {
      const win = await apiGet(winPath);
      state.lastPoints = (win && win.points) || [];
    } catch (e) {
      state.lastPoints = [];
    }
    drawChart(state.lastPoints);
    drawScene3D(state.lastPoints);

    // 侧栏（对照区 / 任务历史）按节流刷新：首轮必刷，之后每 SIDE_REFRESH_EVERY 轮一次。
    // 不 await：侧栏慢或失败都不该拖住 800 ms 的主轮询。
    pollTicks++;
    if (pollTicks === 1 || pollTicks % SIDE_REFRESH_EVERY === 0) refreshSidePanels();

    // 「历史记录」分区可见时顺手跟一次列表（新批次自动出现）；不可见就不打这个接口。
    // activeTab 定义在本文件末尾，但这行在 await 之后才执行，脚本求值早已结束，不会命中 TDZ。
    if (activeTab === 'history' && pollTicks % SIDE_REFRESH_EVERY === 0) refreshHistory();

    // 「多源状态」分区可见时跟一次四态（新批次/新观测自动反映）；不可见就不打接口。
    // 走节流而不是每轮：/sources 每源要查最近成功/失败证据，比 /devices 重得多。
    if (activeTab === 'sources' && pollTicks % SIDE_REFRESH_EVERY === 0) refreshSources();

    // 「交互上下文」同理走节流：/context 要跑惰性过期 + 六源证据 + 冲突检测，
    // 比 /sources 还重，而且它会往 context_conflicts 写留档，绝不能每 800 ms 打一次。
    if (activeTab === 'context' && pollTicks % SIDE_REFRESH_EVERY === 0) refreshContext();

    // 「提醒与纠错」同理走节流，且不传 syncForm：五个接口一起打已经很重，
    // 更不能在用户正往冷却/有效期输入框里打字时把值覆盖掉。
    if (activeTab === 'reminders' && pollTicks % SIDE_REFRESH_EVERY === 0) refreshReminders();

    // 「离线与补传」同理走节流：/sync/status 要聚合五张表的消息流水 + 注入 + 策略。
    if (activeTab === 'sync' && pollTicks % SIDE_REFRESH_EVERY === 0) refreshSync();

    // 「实时拍照」分区可见时跟一次画廊与定时器：定时轮拍每拍一张都是新照片，
    // 只在切 tab 时刷新会让「已拍 3/10」和画廊对不上。首轮必刷（深链直达时
    // switchTab 带 noRefresh，不靠这一条就要等到第 5 轮才有内容），之后节流到 ≈4 s；
    // refreshGallery 内部按内容签名去抖 —— 数据没变就不重建 DOM，图片不会闪。
    if (activeTab === 'camera'
        && (pollTicks === 1 || pollTicks % SIDE_REFRESH_EVERY === 0)) {
      refreshGallery();
      refreshPhotoTimer();
    }
  } catch (e) {
    renderStatus('⚠ ' + e.message, 'error');
  } finally {
    state.busy = false;
    $.refreshBtn.disabled = false;
    $.lastPoll.textContent =
      '最近刷新 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }
}

function rebuildSelect(devs) {
  const sel = $.deviceSel;
  sel.innerHTML = '';
  for (const d of devs) {
    const opt = document.createElement('option');
    opt.value = d.device_id;
    opt.textContent = d.device_id;
    if (d.device_id === state.current) opt.selected = true;
    sel.appendChild(opt);
  }
  const empty = !devs.length;
  sel.disabled = empty;
  $.refreshBtn.disabled = empty;
  if ($.pauseBtn) $.pauseBtn.disabled = empty;
  if ($.resumeBtn) $.resumeBtn.disabled = empty;
  sel.title = empty ? '暂无设备' : '';
}

/* ------------------------------------------------------------------ *
 * 事件 & 启动
 * ------------------------------------------------------------------ */

$.deviceSel.addEventListener('change', () => {
  state.current = $.deviceSel.value;
  poll();
});

$.refreshBtn.addEventListener('click', () => poll());

/* 询问横幅的三个出口（第 9 周补）。放在这里而不是文件末尾：横幅是首屏就存在的
   元素，首轮 poll() 可能在脚本求值时就把 pending 填进去，按钮必须先能点。
   三个动作的语义差别是刻意的：
     · 去处理 —— 只切分区，不改询问状态（人还没回答，板端继续等）
     · 忽略   —— 真的取消（走 /events/respond，与卡片里的「忽略」同一条路径）
     · ×      —— 只收起横幅，角标还在，询问一条没少                        */
const inqGo = el('inquiryGoBtn');
if (inqGo) {
  inqGo.addEventListener('click', () => {
    switchTab('vision');
    // 询问卡是视觉分区的第一张卡；等 refreshVision 画完再滚（请求是异步的）
    setTimeout(() => {
      const card = el('visionAskCard');
      if (card && card.scrollIntoView) {
        card.scrollIntoView({ block: 'center', behavior: 'smooth' });
      }
    }, 600);
  });
}
const inqIgnore = el('inquiryIgnoreBtn');
if (inqIgnore) {
  inqIgnore.addEventListener('click', () => {
    const q = INQUIRY_SIGNAL.top;
    if (!q) return;
    if (!window.confirm('忽略这条询问？\n镜头问题不会因此消失，冷却期过后判出同样问题会再问一次。')) {
      return;
    }
    askRespond(q.request_id, 'cancel', { confirmed: true });
    INQUIRY_SIGNAL.dismissed = q.request_id;   // 立刻收起，不等接口回来
    renderInquiryBanner();
  });
}
const inqClose = el('inquiryCloseBtn');
if (inqClose) {
  inqClose.addEventListener('click', () => {
    const q = INQUIRY_SIGNAL.top;
    INQUIRY_SIGNAL.dismissed = q ? q.request_id : '';
    renderInquiryBanner();
    renderStatus('已收起横幅；视觉分区仍有角标（询问未被取消）', 'info');
  });
}
const inqSpeak = el('inquirySpeakToggle');
if (inqSpeak) {
  inqSpeak.addEventListener('change', () => inquirySpeakEnable(inqSpeak.checked));
  // 恢复上次设置：默认关，只有明确开过才播（答辩现场不该突然出声）
  try {
    inquirySpeakEnable(window.localStorage.getItem('imu_web_inquiry_speak') === '1', true);
  } catch (e) { /* 隐私模式忽略 */ }
}

// 横幅上的倒计时每秒走一格；只改文本节点，不重画整块（按钮不会失焦、不闪）
setInterval(() => {
  const box = el('inquiryBanner');
  const ttl = el('inquiryTtl');
  if (!box || !ttl || box.classList.contains('hidden')) return;
  if (INQUIRY_SIGNAL.top) ttl.textContent = inquiryTtlText(INQUIRY_SIGNAL.top);
}, 1000);

// 窗口尺寸变化时按新宽度重绘（用最近一次的点，避免额外请求）
window.addEventListener('resize', () => drawChart(state.lastPoints || []));

// 标题里的窗口秒数与常量保持同步
if ($.chartWin) $.chartWin.textContent = String(CHART_WINDOW_S);

// 立即轮询一次，再周期轮询
poll();
setInterval(poll, POLL_MS);

// 直播画面独立节拍：与 800 ms 主轮询解耦 —— 摄像头移动时，板端一有新帧
// （seq 变化）就能在 ≤ LIVE_TICK_MS 内换 <img src>，不用干等下一轮主轮询。
// 推流中按 LIVE_TICK_MS(250 ms) 跑；没推流时退到 LIVE_IDLE_TICK_MS(1 s)，
// 避免空闲时白白 4 次/秒打 /api/v1/live。refreshLive 内部另有 busy + 最小间隔
// 双重保护，不会重入或堆积请求。
// 注意：这里只用 setTimeout 排一拍、不在脚本求值阶段读 LIVE —— const LIVE 在
// 本文件靠后的直播小节里定义，同步读会命中 TDZ（与文件顶部那段警告同一个坑）。
function liveTickLoop() {
  Promise.resolve(refreshLive()).finally(() => {
    setTimeout(liveTickLoop, LIVE.active ? LIVE_TICK_MS : LIVE_IDLE_TICK_MS);
  });
}
setTimeout(liveTickLoop, LIVE_TICK_MS);

// 页面加载时先画一次空波形，避免 canvas 区域空白
drawChart([]);

/* ------------------------------------------------------------------ *
 *  按需采集任务（manual capture task）
 *
 *  「仅刷新」只重新拉查询接口；「采集一次最新数据」先 POST 建任务，板端轮询领取后
 *  暂停周期上报、按任务节拍采一批数据并带 request_id 回传，服务端在写库的同一
 *  事务里把任务置 completed。
 * ------------------------------------------------------------------ */

const TASK = {
  samples: 100,      // 单次采集样本数（100 Hz × 1 s）
  rateHz: 100,       // 采样率，与板端 QMA6100P 一致
  timeoutS: 60,      // 任务有效期（服务端过期 → timeout）
  pollMs: 1000,      // 任务状态查询间隔
};

/* 参数表单的可调范围：取「服务端校验」与「板端能力」的交集，避免页面造出必然失败的任务。
 *  服务端 validate_task_request：rate 10-200、count 1-2000、timeout 5-600
 *  板端 main.c：sample_count ≤ TASK_MAX_SAMPLES(600)、rate ≤ TARGET_SAMPLE_FREQ_HZ(100)
 * source 必须是板端上报的 qma6100p、unit 必须是 m/s^2，否则 _check_task_match 判失败，
 * 因此这两项在页面上固定、不开放编辑。 */
const TASK_LIMITS = {
  source: 'qma6100p',
  countMin: 1, countMax: 600,
  rateMin: 10, rateMax: 100,
  timeoutMin: 5, timeoutMax: 600,
  pauseMin: 5, pauseMax: 600, pauseDefault: 120,   // 与服务端 PAUSE_MIN_S/MAX_S 对齐
};

/* 任务类型：capture/camera 由带 request_id 的上传收尾；pause/resume 靠板端 /applied 收尾 */
const TASK_KIND = {
  capture: { text: '按需采集', short: 'capture', spec: (t) => (t.sample_count ?? '—') + ' 点 @ ' + (t.sample_rate_hz ?? '—') + ' Hz' },
  camera: { text: '实时拍照', short: 'camera', spec: () => '拍一帧 640×480 JPEG 并上传（不采样本）' },
  preview: { text: '本地预览', short: 'preview', spec: () => '切换板端 240×240 LCD 相机预览（开/关）' },
  pause: { text: '暂停周期', short: 'pause', spec: (t) => '暂停 ' + (t.duration_s ?? TASK_LIMITS.pauseDefault) + ' s（到期自动恢复）' },
  resume: { text: '恢复周期', short: 'resume', spec: () => '立即恢复周期上报' },
};

function taskKindMeta(kind) {
  return TASK_KIND[kind] || TASK_KIND.capture;
}

/* 已下发超过该秒数仍无 acked_at → 页面给出「回执未收到」提示（纯前端推断，服务端状态不变） */
const NO_ACK_WARN_S = 5;

/* 侧栏（对照区 / 任务历史）刷新节流：主轮询每 800 ms 一次，侧栏每 5 次刷新一次 */
const SIDE_REFRESH_EVERY = 5;
let pollTicks = 0;

const TASK_STATUS_META = {
  submitted: { cls: 'warn', text: '已提交', hint: '等待板端轮询领取（板端每 3 s 轮询一次）' },
  dispatched: { cls: 'warn', text: '已下发', hint: '板端已领取任务，正在采集' },
  acked: { cls: 'warn', text: '设备接收', hint: '板端已回执，采集/上传进行中' },
  completed: { cls: 'ok', text: '完成', hint: '数据已入库，样本来自本组设备' },
  failed: { cls: 'err', text: '失败', hint: '被板端或服务端校验拒绝' },
  timeout: { cls: 'err', text: '超时', hint: '有效期内未完成，不会被再次下发' },
};

const taskState = { rid: '', timer: null, last: null };

function renderTaskBadge(status, dispatch) {
  const base = TASK_STATUS_META[status] || { cls: 'off', text: status || '空闲', hint: '' };
  const meta = Object.assign({}, base);
  const d = dispatch || {};
  const current = d.current_link || {};
  if (status === 'submitted' && current.state === 'offline') {
    meta.text = '已提交 · 设备离线';
    meta.hint = '设备离线，当前无法下发；恢复后未过期仍可领取，过期不补执行';
  } else if (status === 'submitted' && current.state === 'unknown') {
    meta.hint = '链路未知，无法确认设备可达；恢复后未过期可领取，过期不补执行';
  } else if (status === 'timeout' && d.never_dispatched === true) {
    meta.text = '超时 · 未下发';
    meta.hint = '有效期内未被板端领取；已过期，不补执行';
  } else if (status === 'timeout' && d.never_dispatched === false) {
    meta.text = '超时 · 已领取未完成';
    meta.hint = '已领取但未完成；迟到数据只留档';
  }
  if ($.taskBadge) {
    $.taskBadge.className = 'badge ' + meta.cls;
    $.taskBadge.textContent = meta.text;
  }
  return meta;
}

function taskLinkSourceText(source) {
  const names = {
    injected: '故障注入模拟',
    device_reported: '板端自报',
    server_observed: '服务端观测',
    none: '无证据',
  };
  return names[source] || source || '证据未知';
}

/**
 * E4：任务级（控制面）与观测级（数据面）必须分开说明。
 * 不能把 submitted 写死成「设备离线」：链路 unknown 只代表没有证据，
 * 也不能把恢复后尚未过期的任务说成「一定不补执行」。
 */
function taskDispatchHintText(task) {
  const d = (task && task.dispatch) || {};
  const current = d.current_link || null;
  const submit = d.submit_link || {};
  const status = task && task.status;
  const isControl = !!(task && (task.is_control || task.trigger === 'control'));
  const lines = [];
  if (!current) return '';

  if (status === 'submitted' && current.state === 'offline') {
    lines.push('⚠ 设备当前判定离线：' + (current.state_cn || '离线') +
      ' · ' + (current.source_cn || taskLinkSourceText(current.source)) +
      '。任务已提交，但当前无法下发；恢复联网后，若仍在有效期内，板端仍可领取。' +
      '若到期前未恢复，任务会超时且不会补执行。');
  } else if (status === 'submitted' && current.state === 'unknown') {
    const win = (current.window_s !== null && current.window_s !== undefined)
      ? current.window_s : '—';
    lines.push('⚠ 当前无法确认设备可达：最近 ' + win +
      ' s 内没有设备证据（链路未知，不等于在线或已确认离线）。' +
      '任务可能暂时无法下发；恢复联网后，未过期任务仍可被领取，过期不补执行。' +
      (submit.state === 'offline'
        ? ' 创建任务时曾判定设备离线（' + taskLinkSourceText(submit.source) + '）。' : ''));
  } else if (status === 'submitted' && current.state === 'online' &&
             submit.state === 'offline') {
    lines.push('设备已恢复在线，任务尚未过期，等待板端领取；若到期仍未领取则超时不补执行。');
  } else if (status === 'timeout' && d.never_dispatched === true) {
    lines.push('⚠ 任务在有效期内未被板端领取，已超时；不会再次下发或补执行。' +
      (submit.state === 'offline'
        ? ' 创建任务时判定设备离线（' + taskLinkSourceText(submit.source) +
          '）；这是下发失败，不是采集失败。' : ''));
  } else if (status === 'timeout' && d.never_dispatched === false) {
    lines.push('⚠ 板端已领取，但未在有效期内完成；任务已超时。' +
      '迟到上传只留档，不会把本任务改回完成。');
  } else if (status === 'cancelled' && d.never_dispatched === true) {
    lines.push('任务已取消，不会再下发。');
  }

  if ((status === 'submitted' && current.state !== 'online') ||
      (status === 'timeout' && d.never_dispatched === true)) {
    if (isControl) {
      lines.push('控制任务不会进入 outbox：暂停/恢复/预览命令过期不补执行，恢复后需重新下发。');
    } else {
      lines.push('任务命令不会进入 outbox，过期后不补执行。');
    }
    lines.push('板端离线期间自行产生并写入 outbox 的观测/上传，恢复后会按原观测时间补传；' +
      '这是观测级补传，不会让本任务完成。');
  }
  return lines.join(' ');
}

function renderTaskDispatchHint(task) {
  if (!$.taskDispatchHint) return;
  const text = taskDispatchHintText(task);
  $.taskDispatchHint.textContent = text;
  $.taskDispatchHint.classList.toggle('hidden', !text);
}

function renderTask(task, note, upload, photo) {
  if (!task) return;
  const meta = renderTaskBadge(task.status, task.dispatch);
  taskState.last = task;
  taskState.rid = task.request_id || taskState.rid;

  if ($.taskRid) $.taskRid.textContent = task.request_id || '—';
  if ($.taskSpec) {
    // 控制任务（pause/resume）没有采样点数，按类型渲染各自的说明
    $.taskSpec.textContent = taskKindMeta(task.kind).spec(task);
  }
  if ($.taskStatus) {
    let text = meta.text + '（状态码 ' + task.status + '）· ' + meta.hint;
    if (task.error) text += ' · error: ' + task.error;
    if (task.capture) {
      const c = task.capture;
      text += ' · 权限：' + (c.auth_mode_cn || c.auth_mode || '—') +
        '（' + (c.allowed ? '允许' : '拒绝') + '）' +
        ' · 请求人：' + (c.actor || '—') +
        (c.capture_ts_str ? ' · 采集：' + c.capture_ts_str : '');
    }
    if (note) text += ' · ' + note;
    $.taskStatus.textContent = text;
  }
  // 状态机时间戳：服务端返回 *_at_str，未到达的阶段显示占位文案
  if ($.taskDispatched) {
    $.taskDispatched.textContent = task.dispatched_at_str || '—（尚未下发）';
  }
  if ($.taskAcked) {
    $.taskAcked.textContent = task.acked_at_str || '—（尚未回执）';
  }
  if ($.taskCompleted) {
    $.taskCompleted.textContent = task.completed_at_str || '—（未结束）';
  }
  // 关联数据：任务详情接口带回 uploads 摘要（upload），列表接口只有 upload_id
  const up = upload || task.upload || null;
  const kindMeta = taskKindMeta(task.kind);
  if ($.taskUploadId) {
    if (task.kind === 'camera') {
      // 拍照任务不产生样本批次：任务详情接口带回关联照片（photo），直接显示照片信息
      const ph = photo || task.photo || null;
      $.taskUploadId.textContent = ph
        ? ('照片 #' + ph.id + '（' + (ph.size_kb ?? '—') + ' KB · ' +
           (ph.width ?? '?') + '×' + (ph.height ?? '?') + ' · ' +
           (ph.received_at_str || '—') + '）')
        : '—（尚无照片：板端拍好并 POST /api/v1/photos 后才有关联照片）';
    } else if (up && up.id) {
      $.taskUploadId.textContent = up.id + '（' + (up.trigger || 'manual') + ' · ' +
        (up.sample_count ?? '—') + ' 点 · ' + (up.received_at_str || '—') + '）';
    } else if (task.upload_id) {
      $.taskUploadId.textContent = String(task.upload_id);
    } else if (task.kind && task.kind !== 'capture') {
      // 暂停/恢复不产生观测数据，靠板端 /applied 收尾，永远没有关联批次
      $.taskUploadId.textContent = '—（' + kindMeta.text + '任务不产生批次，靠板端 /applied 收尾）';
    } else {
      $.taskUploadId.textContent = '—（任务未完成，暂无关联批次）';
    }
  }
  if ($.taskExpires) {
    if (task.terminal) {
      $.taskExpires.textContent = task.completed_at_str
        ? '已结束 ' + task.completed_at_str
        : '已结束';
    } else {
      const left = Number(task.expires_in_s);
      $.taskExpires.textContent = isFinite(left)
        ? (left > 0 ? left.toFixed(0) + ' s 后超时' : '已过期')
        : '—';
    }
  }
  renderNoAckHint(task);
  renderTaskDispatchHint(task);
}

/** 「回执未收到」提示：板端 ack 失败只在设备日志里可见，服务端会一直停在 dispatched */
function renderNoAckHint(task) {
  if (!$.taskAckHint) return;
  const dispatched = Number(task && task.dispatched_at);
  const waiting = !!(task && task.status === 'dispatched' &&
                     isFinite(dispatched) && dispatched > 0);
  if (!waiting) {
    $.taskAckHint.classList.add('hidden');
    $.taskAckHint.textContent = '';
    return;
  }
  const waited = Math.max(0, Date.now() / 1000 - dispatched);
  $.taskAckHint.classList.remove('hidden');
  $.taskAckHint.textContent = waited >= NO_ACK_WARN_S
    ? '⚠ 已下发 ' + waited.toFixed(0) + ' s 仍未收到设备回执（acked_at）：板端回执失败只在设备'
      + '串口日志里可见，服务端状态会保持 dispatched 直到有效期结束。请查板端 [task] 日志；'
      + '任务仍可能在有效期内靠数据回传（带 request_id 的上报）直接完成。'
    : '已下发 ' + waited.toFixed(1) + ' s，等待设备回执（超过 ' + NO_ACK_WARN_S + ' s 会提示）。';
}

function stopTaskWatch() {
  if (taskState.timer) {
    clearInterval(taskState.timer);
    taskState.timer = null;
  }
}

/** 以 1 s 间隔查询 /api/v1/tasks/{request_id}，终态后停止并补拉一次数据 */
function watchTask(requestId) {
  stopTaskWatch();
  const tick = async () => {
    try {
      const data = await apiGet('/api/v1/tasks/' + encodeURIComponent(requestId));
      renderTask(data.task, undefined, data.upload, data.photo);
      if (data.task && data.task.terminal) {
        stopTaskWatch();
        // 控制任务（pause/resume）的终态就是 device_control 已被写入的时刻，立刻回读
        refreshControl();
        // 拍照任务的终态 = 照片已入库，立刻刷新画廊（不用等下一次侧栏刷新）
        if (data.task.kind === 'camera') refreshGallery();
        poll();          // 任务完成后立刻刷新数据面板，不用等下一次轮询
      }
    } catch (e) {
      stopTaskWatch();
      renderStatus('⚠ 任务状态查询失败：' + e.message, 'error');
    }
  };
  taskState.timer = setInterval(tick, TASK.pollMs);
  tick();
}

/** 打开页面/切换设备时回填该设备最近的任务与任务历史（列表按 created_at 倒序） */
async function refreshLatestTask() {
  if (!state.current) return;
  try {
    const data = await apiGet('/api/v1/tasks?device_id=' +
                              encodeURIComponent(state.current) + '&limit=20');
    const tasks = data.tasks || [];
    renderTaskHistory(tasks);
    const task = tasks[0];
    if (!task) return;
    renderTask(task, task.terminal ? '历史任务（已结束）' : '继续跟踪');
    if (!task.terminal) {
      watchTask(task.request_id);
    } else if (task.kind === 'camera') {
      // 历史拍照任务：关联照片只在任务详情接口里（列表接口只有 upload_id），
      // 补一次详情请求，任务卡片才能显示「照片 #id（尺寸/大小/时间）」。
      try {
        const detail = await apiGet('/api/v1/tasks/' + encodeURIComponent(task.request_id));
        renderTask(detail.task, '历史任务（已结束）', detail.upload, detail.photo);
      } catch (e) {
        /* 详情接口不可用：保留列表渲染结果（不显示照片信息，不影响主面板） */
      }
    }
  } catch (e) {
    /* 任务接口不可用不应影响主面板 */
  }
}

/** request_id 是 32 位十六进制，表格里只显示头尾（完整值放在 title 属性里） */
function shortRid(rid) {
  if (!rid) return '—';
  return rid.length > 10 ? rid.slice(0, 6) + '…' + rid.slice(-4) : rid;
}

/** 任务耗时：created_at → completed_at（未结束则显示已过时间） */
function taskDuration(t) {
  const start = Number(t && t.created_at);
  if (!isFinite(start) || start <= 0) return '—';
  const end = Number(t.completed_at) || (Date.now() / 1000);
  return (t.completed_at ? '' : '进行中 ') + Math.max(0, end - start).toFixed(1) + ' s';
}

/** 任务历史表：最近 20 条任务（类型/状态/参数/关联批次 upload_id/耗时） */
function renderTaskHistory(tasks) {
  const list = tasks || [];
  if ($.taskHistoryInfo) {
    $.taskHistoryInfo.textContent = list.length
      ? '· ' + (state.current || '') + ' · 已完成 ' +
        list.filter((t) => t.status === 'completed').length + ' 条'
      : '· 暂无任务记录';
  }
  const body = $.taskHistoryBody;
  if (!body) return;
  if (!list.length) {
    body.innerHTML = '<tr><td colspan="7">—（本设备还没有任务）</td></tr>';
    return;
  }
  const frag = document.createDocumentFragment();
  for (const t of list) {
    const meta = TASK_STATUS_META[t.status] || { cls: 'off', text: t.status };
    const kind = taskKindMeta(t.kind);
    const tr = document.createElement('tr');
    tr.innerHTML =
      '<td>' + (t.created_at_str || '—') + '</td>' +
      '<td>' + kind.text + '</td>' +
      '<td title="' + (t.request_id || '') + '">' + shortRid(t.request_id) + '</td>' +
      '<td>' + taskSpecShort(t) + '</td>' +
      '<td>' + meta.text + '（' + (t.status || '—') + '）</td>' +
      '<td>' + (t.upload_id ?? '—') + '</td>' +
      '<td>' + taskDuration(t) + '</td>';
    frag.appendChild(tr);
  }
  body.innerHTML = '';
  body.appendChild(frag);
}

/** 历史表里的参数列：采集任务显示「点数 @ Hz」，控制任务显示自己的语义（板端不采数据） */
function taskSpecShort(t) {
  const kind = taskKindMeta(t.kind);
  if ((t.kind || 'capture') === 'capture') {
    return (t.sample_count ?? '—') + ' @ ' + (t.sample_rate_hz ?? '—');
  }
  if (t.kind === 'pause') {
    return '暂停 ' + (t.duration_s ?? TASK_LIMITS.pauseDefault) + ' s';
  }
  return kind.spec(t);
}

/** 对照区：同设备「最近一批 manual」vs「最近一批 periodic」（后端只多了一个 trigger 过滤） */
async function renderCompare() {
  const body = $.cmpBody;
  if (!body || !state.current) return;
  const base = '/api/v1/latest?device_id=' + encodeURIComponent(state.current);
  let manual = null, periodic = null;
  try {
    const [m, p] = await Promise.all([
      apiGet(base + '&trigger=manual'),
      apiGet(base + '&trigger=periodic'),
    ]);
    manual = (m && m.found) ? m.upload : null;
    periodic = (p && p.found) ? p.upload : null;
  } catch (e) {
    body.innerHTML = '<tr><td colspan="6">—（对照数据查询失败：' + e.message + '）</td></tr>';
    return;
  }
  const row = (label, up) => {
    if (!up) {
      return '<tr><td>' + label + '</td><td colspan="5">—（该设备还没有这类批次）</td></tr>';
    }
    return '<tr><td>' + label + '</td>' +
      '<td>' + (up.id ?? '—') + '</td>' +
      '<td>' + (up.sample_count ?? '—') + '</td>' +
      '<td>' + fmtTsMs(up.ts_ms) + '　(' + (up.ts_ms ?? '—') + ')</td>' +
      '<td>' + (up.received_at_str || '—') + '</td>' +
      '<td>' + shortRid(up.request_id) + '</td></tr>';
  };
  body.innerHTML = row('manual（按需采集）', manual) + row('periodic（周期上报）', periodic);
  if ($.cmpInfo) {
    $.cmpInfo.textContent = manual && periodic
      ? '· 两类批次各有记录 · ' + (state.current || '')
      : '· 缺一类批次（板端可能在暂停周期上报或尚未手动采集）';
  }
}

/** 侧栏刷新：对照区 + 任务历史 + 周期上报控制 + 照片画廊
 *  （切设备 / 建任务 / 终态 / 主轮询节流都会调用） */
function refreshSidePanels() {
  renderCompare();
  refreshLatestTask();
  refreshControl();
  refreshGallery();
  refreshCaptureAudit();  // 第 7 周：采集权限/审计表（节流 4 s）
  refreshEvents(true);    // 闭环事件：详细卡片每轮已刷新，这里补齐流水表
}

/** URL 参数（?source=&samples=&rate=&timeout=&pause=）覆盖表单初值，便于自动化构造任务参数 */
function syncFormFromUrl() {
  let params;
  try {
    params = new URLSearchParams(window.location.search);
  } catch (e) {
    return;      // 不支持 URLSearchParams 的环境忽略
  }
  // 属性与属性值一起写：属性值让无头浏览器 dump-dom 也能看到实际生效的参数
  const set = (elem, key) => {
    const v = params.get(key);
    if (!elem || !v) return;
    elem.value = v;
    elem.setAttribute('value', v);
  };
  set($.sourceSel, 'source');
  set($.countInput, 'samples');
  set($.rateInput, 'rate');
  set($.timeoutInput, 'timeout');
  set($.pauseInput, 'pause');
}

/** 读取参数表单；越界/非整数抛错（不发请求，错误信息直接显示在状态条） */
function readTaskParams() {
  const num = (label, raw, low, high) => {
    const n = Number(raw);
    if (!Number.isInteger(n) || n < low || n > high) {
      throw new Error(label + ' 必须是 ' + low + '-' + high +
                      ' 的整数（当前 ' + raw + '）');
    }
    return n;
  };
  const source = String(($.sourceSel && $.sourceSel.value) || TASK_LIMITS.source).trim();
  return {
    source: source || TASK_LIMITS.source,
    sample_count: num('样本数', ($.countInput && $.countInput.value) || TASK.samples,
                      TASK_LIMITS.countMin, TASK_LIMITS.countMax),
    sample_rate_hz: num('采样率 Hz', ($.rateInput && $.rateInput.value) || TASK.rateHz,
                        TASK_LIMITS.rateMin, TASK_LIMITS.rateMax),
    timeout_s: num('有效期 s', ($.timeoutInput && $.timeoutInput.value) || TASK.timeoutS,
                   TASK_LIMITS.timeoutMin, TASK_LIMITS.timeoutMax),
  };
}

/** 点击「采集一次最新数据」：按表单参数建任务 → 跟踪到终态 */
async function captureOnce() {
  return createTask('capture');
}

/** 点击「暂停周期」：建 kind=pause 任务（带 duration_s），板端 applied 后即生效 */
async function pausePeriodic() {
  return createTask('pause');
}

/** 点击「恢复周期」：建 kind=resume 任务，提前结束暂停窗口 */
async function resumePeriodic() {
  return createTask('resume');
}

/** 读取「暂停时长」输入（服务端允许 5-600 s 整数，默认 120） */
function readPauseDuration() {
  const raw = ($.pauseInput && $.pauseInput.value) || TASK_LIMITS.pauseDefault;
  const n = Number(raw);
  if (!Number.isInteger(n) || n < TASK_LIMITS.pauseMin || n > TASK_LIMITS.pauseMax) {
    throw new Error('暂停时长必须是 ' + TASK_LIMITS.pauseMin + '-' +
                    TASK_LIMITS.pauseMax + ' 的整数（当前 ' + raw + '）');
  }
  return n;
}

/** 建一条任务（capture / pause / resume 共用同一条链路，只有 kind 与收尾方式不同） */
async function createTask(kind, extra) {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备：下拉来自 /api/v1/devices，板端至少上传过一次才会出现', 'error');
    return null;
  }
  const body = { device_id: state.current, kind: kind, timeout_s: TASK.timeoutS };
  try {
    if (kind === 'capture') {
      const params = readTaskParams();
      body.source = params.source;
      body.sample_count = params.sample_count;
      body.sample_rate_hz = params.sample_rate_hz;
      body.timeout_s = params.timeout_s;
    } else if (kind === 'camera') {
      // 第 13 周：TTL 与按张保留期由「远程抓拍控制台」提供。
      // retention_days 留空就**不传**，服务端退回全局保留策略（不要传 0/null）。
      body.timeout_s = (extra && extra.timeout_s) || CAPTURE_DEFAULT_TTL_S;
      body.source = ($.sourceSel && $.sourceSel.value) || TASK_LIMITS.source;
      if (extra && extra.retention_days) body.retention_days = extra.retention_days;
    } else {
      // 控制任务不采数据，但仍需合法的 source/unit/sample_*（服务端 NOT NULL 字段）
      body.source = ($.sourceSel && $.sourceSel.value) || TASK_LIMITS.source;
      if (kind === 'pause') {
        body.duration_s = (extra && extra.duration_s) ?? readPauseDuration();
      }
    }
  } catch (e) {
    renderStatus('⚠ 任务参数不合法：' + e.message, 'error');
    return null;
  }

  const buttons = kind === 'capture' ? [$.captureBtn]
                : (kind === 'camera' ? [$.photoBtn]
                : (kind === 'preview' ? [$.previewBtn] : [$.pauseBtn, $.resumeBtn]));
  for (const b of buttons) if (b) b.disabled = true;
  try {
    const data = await apiPost('/api/v1/tasks', body);
    renderTask(data.task,
                data.duplicate ? '已复用未完成任务，未产生并行任务'
                               : (data.superseded ? '任务已创建（旧的反方向控制任务被取代）'
                                                  : '任务已创建'));
    watchTask(data.task.request_id);
    renderStatus('', 'hidden');
    refreshControl();       // 控制任务：板端 applied 前仍显示旧状态，倒计时会实时刷新
    refreshSidePanels();
    return data.task;
  } catch (e) {
    renderStatus('⚠ 创建任务失败（' + kind + '）：' + e.message, 'error');
    return null;
  } finally {
    for (const b of buttons) if (b) b.disabled = false;
  }
}

/* ------------------------------------------------------------------ *
 *  周期上报控制卡片（暂停 / 恢复）
 *
 *  真相源是服务端的 device_control 表（由板端 POST /applied 写入），页面通过
 *  GET /api/v1/control 读取；paused_until 到点后服务端惰性归零，所以这里显示
 *  的「剩余」与板端自动恢复时刻一致，不需要前端自己猜。
 * ------------------------------------------------------------------ */

/** 渲染暂停状态：徽标 + 状态/剩余/自动恢复时刻/最近控制任务/更新时间 */
function renderPeriodicControl(control) {
  const c = control || {};
  const paused = !!c.periodic_paused;
  if ($.ctrlBadge) {
    $.ctrlBadge.className = 'badge ' + (paused ? 'warn' : 'ok');
    $.ctrlBadge.textContent = paused ? '停止中' : '上报中';
  }
  if ($.ctrlState) {
    $.ctrlState.textContent = paused
      ? '已暂停（板端不再上传周期批次）'
      : '正常周期上报（每 1 s 一批 100 点）';
  }
  if ($.ctrlRemaining) {
    const left = Number(c.remaining_s);
    $.ctrlRemaining.textContent = paused
      ? (isFinite(left) ? Math.max(0, left).toFixed(0) + ' s 后自动恢复' : '—')
      : '—（未暂停）';
  }
  if ($.ctrlUntil) {
    $.ctrlUntil.textContent = paused
      ? (c.paused_until_str || '—') + '（板端自愈 + 服务端惰性归零）'
      : '—（未暂停）';
  }
  if ($.ctrlRid) {
    $.ctrlRid.textContent = c.request_id || '—（还没有控制任务）';
  }
  if ($.ctrlUpdated) {
    $.ctrlUpdated.textContent = c.updated_at_str || '—';
  }
}

/** 拉一次 /api/v1/control（主轮询节流触发 + 建控制任务后立即调用） */
async function refreshControl() {
  if (!state.current || !$.ctrlBadge) return;
  try {
    const data = await apiGet('/api/v1/control?device_id=' +
                              encodeURIComponent(state.current));
    renderPeriodicControl(data.control);
  } catch (e) {
    /* 控制接口不可用不应影响主面板 */
  }
}

/* ------------------------------------------------------------------ *
 *  摄像头实时画面（直播：板端长按 Button A 推流）
 *
 *  链路：板端长按 Button A（2 s）→ live_stream_task 每 ~250 ms 拍一帧
 *  640×480 JPEG 并 POST /api/v1/live?device_id=…&ts_ms=…&w=…&h=… →
 *  服务端只把最新一帧留在内存（不落盘、不入库、不建任务）→ 本页由独立节拍
 *  liveTickLoop() 调 refreshLive()（推流中 250 ms、空闲 1 s）：GET /api/v1/live
 *  看状态，seq 变了才去 GET /api/v1/live/frame 刷新 <img>（额外带 &seq= 防缓存）。
 *  active=false（超过 timeout_s 没有新帧）= 板端已停止推流 / 断网 / 掉电：
 *  画面保留最后一帧并标记「已停止」，而不是报错。
 * ------------------------------------------------------------------ */

const LIVE = { busy: false, lastAt: 0, lastSeq: -1, device: '', active: false };

/* 第 7 周：采集权限。Token 只放 sessionStorage，关闭标签即失效；
 * 服务端仍以 SENSOR_AUTH_MODE=open/token 决定是否强制。 */
const CAPTURE = { auth: null, tokenKey: 'sensorCaptureToken', busy: false };

function captureTokenValue() {
  try {
    return sessionStorage.getItem(CAPTURE.tokenKey) || '';
  } catch (e) {
    return '';
  }
}

function captureAuthHeaders() {
  const token = captureTokenValue();
  return token ? { 'Authorization': 'Bearer ' + token } : {};
}

function saveCaptureToken(value) {
  try {
    if (value) sessionStorage.setItem(CAPTURE.tokenKey, value);
    else sessionStorage.removeItem(CAPTURE.tokenKey);
  } catch (e) { /* 隐私模式忽略 */ }
}

/** 未推流 / 查询失败 / 无帧时统一走这里：占位提示 + 隐藏 <img> + 徽章与元信息 */
function renderLiveOff(text, meta, badgeText) {
  if ($.liveImg) $.liveImg.classList.add('hidden');
  if ($.liveOff) {
    $.liveOff.classList.remove('hidden');
    $.liveOff.textContent = text ||
      '—（板端长按 Button A 2 s 开启推流后，此处自动显示实时画面）';
  }
  if ($.liveMeta) $.liveMeta.textContent = meta || '—';
  if ($.liveBadge) {
    $.liveBadge.className = 'badge off';
    $.liveBadge.textContent = badgeText || '未推流';
  }
}

/** 直播状态 → 元信息文本（多行，CSS 用 white-space: pre-line 渲染） */
function liveMetaText(st, dev) {
  const age = (st.age_ms == null) ? '—' : (st.age_ms / 1000).toFixed(1) + ' s 前';
  return '设备：' + dev +
    '\n帧序号 seq：' + (st.seq ?? '—') +
    '\n分辨率：' + (st.width ?? '?') + '×' + (st.height ?? '?') +
    '\n单帧大小：' + (st.bytes ? (st.bytes / 1024).toFixed(1) + ' KB' : '—') +
    '\n最近一帧：' + (st.received_at_str || '—') + '（' + age + '）' +
    '\n板端拍摄时刻：' + (st.ts_ms_str || '—') +
    '\n来源 IP：' + (st.ip || '—') +
    '\n名义帧率：约 ' + (st.nominal_fps ?? '—') + ' fps（阈值 ' + st.timeout_s + ' s 无帧即视为停止）';
}

/** 独立节拍 liveTickLoop() 与主轮询都会调用（不 await）：只取最新一帧，
 *  没有新帧就不动 <img>；同时把 LIVE.active 回写，供节拍在 250 ms / 1 s 间切换。 */
async function refreshLive() {
  const img = $.liveImg;
  if (!img) return;
  const now = Date.now();
  if (LIVE.busy || now - LIVE.lastAt < LIVE_POLL_MIN_MS) return;
  LIVE.busy = true;
  LIVE.lastAt = now;
  try {
    // 未选设备时也查一次：板端可能正在推流、却还没上传过 IMU 周期数据（下拉里暂时没有它）
    const q = state.current ? '?device_id=' + encodeURIComponent(state.current) : '';
    let st = await apiGet('/api/v1/live' + q);
    if (LIVE.device !== (st.device_id || '')) {
      LIVE.lastSeq = -1;
      LIVE.device = st.device_id || '';
    }

    let dev = st.device_id || '';
    if (!dev) {
      const hot = (st.devices || []).find((d) => d.active) ||
                  (st.devices || [])[0] || null;
      if (!hot) {
        LIVE.active = false;
        renderLiveOff();
        if ($.liveInfo) $.liveInfo.textContent = '· 暂无设备推流';
        return;
      }
      dev = hot.device_id;
      st = await apiGet('/api/v1/live?device_id=' + encodeURIComponent(dev));
      if (LIVE.device !== dev) {
        LIVE.lastSeq = -1;
        LIVE.device = dev;
      }
    }

    if ($.liveTimeoutS && st.timeout_s) $.liveTimeoutS.textContent = String(st.timeout_s);
    if ($.liveInfo) $.liveInfo.textContent = '· ' + dev;
    LIVE.active = !!st.active;   // 决定独立节拍用 250 ms（推流中）还是 1 s（空闲）

    const meta = liveMetaText(st, dev);
    if (!st.seq) {      // 该设备从未推过流（服务端内存里没有它的帧）
      renderLiveOff('—（' + dev + ' 尚未推流：长按 Button A 2 s；若已按仍无画面，'
                    + '看板端 LCD / 串口状态（Live: no mem / no WiFi / no camera）',
                    meta, '未推流');
      return;
    }

    if (st.seq !== LIVE.lastSeq) {
      LIVE.lastSeq = st.seq;
      // 服务端已带 Cache-Control: no-store；seq 兜底避免浏览器复用上一帧
      img.src = resUrl('/api/v1/live/frame?device_id=' + encodeURIComponent(dev) +
                '&seq=' + st.seq + '&t=' + now);
    }
    img.classList.remove('hidden');
    if ($.liveOff) $.liveOff.classList.add('hidden');
    if ($.liveMeta) $.liveMeta.textContent = meta;
    if ($.liveBadge) {
      $.liveBadge.className = 'badge ' + (st.active ? 'ok' : 'warn');
      $.liveBadge.textContent = st.active
        ? ('推流中 · ' + (st.width ?? '?') + '×' + (st.height ?? '?'))
        : '已停止（保留最后一帧）';
    }
  } catch (e) {
    LIVE.active = false;
    renderLiveOff('—（直播状态查询失败：' + e.message + '）', '—', '查询失败');
  } finally {
    LIVE.busy = false;
  }
}

/* ------------------------------------------------------------------ *
 *  闭环事件（板端按键触发 → 本地反馈 → 远端显示 → 回应/取消）
 *
 *  方向与页面上其它卡片相反：**板端发起、Web 接收**。
 *    板端按触发键 → POST /api/v1/events/trigger（request_id 由板端生成）
 *    → 本卡片从 GET /api/v1/events 读到它，显示「待处理」
 *    → 本页点「回应 / 取消 / 确认完成」走 POST /api/v1/events/respond
 *    → 板端每 1 s 轮询 GET /api/v1/events/status，看到终态就闪灯 + 显示 DONE
 *  刻意不做 Web 端「下发触发」按钮：触发只能来自板子上的物理按键，
 *  否则「本地反馈先于网络」这条设计（trigger 前灯已闪）就无从验证。
 * ------------------------------------------------------------------ */

/** 板端触发时刻：优先用板端 NTP 时间戳（epoch ms），缺失时退回服务端接收时间 */
function fmtEventDeviceTs(ev) {
  if (!ev || !ev.device_ts_ms) return '—（板端未带时间）';
  return fmtTsMs(ev.device_ts_ms);
}

/** 禁用/启用三个响应按钮（终态事件不允许再响应） */
function setEventButtons(enabled) {
  const can = !!enabled;
  for (const b of [$.eventAcceptBtn, $.eventCancelBtn, $.eventConfirmBtn]) {
    if (b) b.disabled = !can;
  }
}

/** 按钮话术随事件类型切换：视觉询问的 confirm 会附带重拍，叫「确认完成」会误导 */
function setEventButtonLabels(isVision) {
  const cn = isVision ? VISION_ASK_ACTION_CN : EVENT_ACTION_CN;
  for (const [btn, action] of [[$.eventAcceptBtn, 'accept'],
                               [$.eventCancelBtn, 'cancel'],
                               [$.eventConfirmBtn, 'confirm']]) {
    if (btn) btn.textContent = isVision ? cn[action] : cn[action] + '（' + action + '）';
  }
}

function renderEventDetail(ev) {
  if (!ev) {
    $.eventRid.textContent = '—';
    $.eventStatus.textContent = '暂无事件（板端按触发键后会出现在这里）';
    $.eventSource.textContent = '—';
    $.eventDeviceTs.textContent = '—';
    $.eventCreated.textContent = '—';
    $.eventResponded.textContent = '—';
    $.eventTtl.textContent = '—';
    setEventButtons(false);
    setEventButtonLabels(false);
    state.eventRid = '';
    state.eventIsVision = false;
    return;
  }

  state.eventRid = ev.request_id;
  state.eventIsVision = !!ev.is_vision;
  const actionCn = ev.is_vision ? VISION_ASK_ACTION_CN : EVENT_ACTION_CN;
  $.eventRid.textContent = ev.request_id;
  $.eventStatus.textContent = ev.status_cn + '（' + ev.status + '）'
    + (ev.terminal ? ' · 已终结' : '');
  $.eventSource.textContent = ev.device_id + ' / ' + (ev.kind_cn || ev.kind)
    + (ev.is_vision && ev.photo_id ? ' · 照片 #' + ev.photo_id : '');
  $.eventDeviceTs.textContent = fmtEventDeviceTs(ev);
  $.eventCreated.textContent = ev.created_at_str || fmtTsMs(ev.created_at * 1000);
  $.eventResponded.textContent = ev.responded_at_str
    ? (actionCn[ev.response] || ev.response || '—')
      + ' · ' + (EVENT_BY_CN[ev.responded_by] || ev.responded_by || '—')
      + ' · ' + ev.responded_at_str
    : '—（尚无响应）';
  $.eventTtl.textContent = ev.terminal
    ? '已结束'
    : (ev.ttl_left_s > 0 ? ev.ttl_left_s.toFixed(0) + ' s 后过期' : '已过期');

  // 终态事件没有可响应动作；待处理/已回应才能点
  setEventButtons(!ev.terminal);
  setEventButtonLabels(!!ev.is_vision);
}

/** 表格 caption 统一口径：讲清「现在显示几条」与「一共有几条」。
 *
 * 旧写法是 caption 里硬编码「最近 8 条」，而列表永远被 limit 填满，于是
 * 数字看起来永远不变（用户实测反馈）。现在按实际条数生成：
 *   total=0        → 暂无记录
 *   shown<total    → 最近 8 条 / 共 15 条
 *   shown>=total   → 共 3 条
 *
 * total 不是数字（服务端是没升级 total 字段的旧版进程）时只写「最近 N 条」：
 * 这时 N 一定等于 limit，写成「共 N 条」就是一个永远不动的假总数 —— 正是
 * 本次要修的那个 bug。宁可说得少，也不能说错。
 */
function setTableCaption(id, shown, total, orderText, note) {
  const cap = el(id);
  if (!cap) return;
  if (typeof total !== 'number') {
    cap.textContent = (shown ? '最近 ' + shown + ' 条' : '暂无记录')
                      + '（' + orderText + (note ? '；' + note : '') + '）';
    return;
  }
  if (!total) {
    cap.textContent = '暂无记录（' + orderText + '）';
    return;
  }
  const head = shown < total ? '最近 ' + shown + ' 条 / 共 ' + total + ' 条'
                             : '共 ' + total + ' 条';
  cap.textContent = head + '（' + orderText + '）';
}

function renderEventHistory(list) {
  if (!$.eventHistoryBody) return;
  if (!list.length) {
    $.eventHistoryBody.innerHTML =
      '<tr><td colspan="8">—（该设备还没有闭环事件）</td></tr>';
    return;
  }
  $.eventHistoryBody.innerHTML = '';
  for (const ev of list) {
    const tr = document.createElement('tr');
    const cells = [
      ev.created_at_str || '—',
      /* 第 9 周起 events 混装两类：alert=板端按键、vision_*=视觉询问。
       * 单列一栏，避免让人靠按钮文案反推这条是不是视觉。 */
      ev.kind_cn || ev.kind || '—',
      ev.request_id.slice(0, 12) + '…',
      ev.device_id,
      ev.status_cn,
      (ev.is_vision ? VISION_ASK_ACTION_CN : EVENT_ACTION_CN)[ev.response]
        || ev.response || '—',
      EVENT_BY_CN[ev.responded_by] || ev.responded_by || '—',
      ev.closed_at_str || '—',
    ];
    for (const c of cells) {
      const td = document.createElement('td');
      td.textContent = c;
      tr.appendChild(td);
    }
    $.eventHistoryBody.appendChild(tr);
  }
}

/** 拉取闭环事件：刷新卡片 + 流水表。静默失败，不影响主面板。
 *
 * 只查 kind=alert（板端按键）。视觉主动询问虽然也写 events 表，但它有自己的
 * 卡片与队列（/api/v1/vision/inquiries），列表与计数都分开 —— 混在一起时
 * 「这条到底是按键还是视觉」要靠读按钮文案反推，计数也会互相污染。
 */
async function refreshEvents(withHistory) {
  if (!state.current) return;
  try {
    const data = await apiGet('/api/v1/events?device_id=' +
                              encodeURIComponent(state.current) +
                              '&kind=alert&limit=' + EVENT_LIMIT);
    const list = (data && data.events) || [];
    /* total 由后端全量统计；缺失 = 服务端还是旧版进程（没重启）。
     * 这时不要用 list.length 冒充总数：它恒等于 limit，就是"永远 8 条"。 */
    const total = (data && typeof data.total === 'number') ? data.total : null;
    if (total === null) {
      console.warn('[events] 服务端未返回 total（旧版进程），计数退回「最近 N 条」；'
                   + '重启服务即可恢复全量计数');
    }
    renderEventDetail(list[0] || null);
    /* 流水表只在节流轮次（或响应动作后）重画：它和"待处理"提示不同，
     * 不需要 800 ms 刷新一次，避免每轮都重建 8 行 DOM。 */
    if (withHistory) {
      renderEventHistory(list);
    }
    setTableCaption('eventHistoryCaption', list.length, total, '按触发时间倒序',
                    total === null ? '服务端未重启，暂无总数' : '');

    const pending = (data && data.pending) || 0;
    const cls = pending > 0 ? 'err' : (list.length ? 'ok' : 'off');
    const txt = pending > 0 ? pending + ' 条待处理'
              : (total ? '共 ' + total + ' 条'
                       : (list.length ? '最近 ' + list.length + ' 条' : '无事件'));
    /* 不能复用 renderBadge()：它把 id 写死成 stateBadge（数据卡片专用），
     * 这里必须用自己的 id，否则下一轮 el('eventBadge') 会拿到 null。 */
    $.eventBadge.outerHTML = '<span id="eventBadge" class="badge ' + cls + '">'
                             + txt + '</span>';
    $.eventBadge = el('eventBadge');
  } catch (e) {
    if (withHistory) {
      $.eventStatusLine.textContent = '—（事件查询失败：' + e.message + '）';
    }
  }
}

/** 对当前事件发送响应动作 */
async function respondEvent(action) {
  const rid = state.eventRid;
  if (!rid) return;
  if (action === 'cancel' &&
      !window.confirm('确认取消闭环事件 ' + rid.slice(0, 12) + '… ？')) {
    return;
  }
  setEventButtons(false);
  const actionCn = state.eventIsVision ? VISION_ASK_ACTION_CN : EVENT_ACTION_CN;
  try {
    const res = await apiPost('/api/v1/events/respond',
                              { request_id: rid, action: action, by: 'web' });
    const task = res && res.recapture_task;
    $.eventStatusLine.textContent = '已发送「' + (actionCn[action] || action) + '」：'
      + new Date().toLocaleTimeString('zh-CN', { hour12: false })
      + (task ? ' · 重拍任务 ' + shortRid(task.request_id) + ' 已下发' : '');
    if (task && task.request_id) watchTask(task.request_id);
    await refreshEvents(true);
    if (state.eventIsVision) refreshVision();
  } catch (e) {
    $.eventStatusLine.textContent = '⚠ 响应失败：' + e.message;
    setEventButtons(true);
  }
}

if ($.eventAcceptBtn) {
  $.eventAcceptBtn.addEventListener('click', () => respondEvent('accept'));
  $.eventCancelBtn.addEventListener('click', () => respondEvent('cancel'));
  $.eventConfirmBtn.addEventListener('click', () => respondEvent('confirm'));
}

/* ------------------------------------------------------------------ *
 *  实时拍照（kind=camera 任务 + 照片画廊）
 *
 *  链路：点「拍一张照片」→ POST /api/v1/tasks {kind:"camera"} →
 *  板端 ≤3 s 轮询领取 → 拍一帧 640×480 JPEG 原样 POST /api/v1/photos →
 *  服务端落盘 + 入库并在同一事务里把任务置 completed。
 *  画廊数据来自 GET /api/v1/photos?device_id=…&limit=12（新的在前），
 *  每张照片的缩略图直接用 GET /api/v1/photos/{id}，删除走
 *  DELETE /api/v1/photos/{id}（服务端同时删库行与磁盘文件）。
 * ------------------------------------------------------------------ */

/** HTML 转义：审计表的 actor/reason 是服务端可控文本，但 mode 等字段仍统一转义。 */
function escapeHtml(value) {
  return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[ch]));
}

/** 当前权限模式 / 主体（不返回 Token 值） */
async function refreshCaptureAuth() {
  try {
    const data = await apiGet('/api/v1/auth/status');
    CAPTURE.auth = data.auth || null;
  } catch (e) {
    CAPTURE.auth = null;
  }
  const a = CAPTURE.auth || {};
  const mode = a.mode || 'open';
  if ($.captureAuthBadge) {
    const ok = mode === 'open' || a.authenticated;
    $.captureAuthBadge.className = 'badge ' + (ok ? (mode === 'open' ? 'warn' : 'ok') : 'err');
    $.captureAuthBadge.textContent = mode === 'open'
      ? '开放模式'
      : (a.authenticated ? ('Token · ' + (a.role || '?')) : '需要 Token');
  }
  if ($.captureAuthInfo) {
    $.captureAuthInfo.textContent = '· 请求人 ' + (a.actor || '—') +
      (a.can_capture ? ' · 可拍照' : ' · 不可拍照');
  }
  if ($.captureToken) $.captureToken.value = captureTokenValue();
  if ($.captureTokenHint) {
    $.captureTokenHint.textContent = mode === 'open'
      ? '当前 open：只记录、不拦截；设 SENSOR_AUTH_MODE=token 才强制'
      : (a.authenticated ? '已带 Token（role=' + (a.role || '?') + '）'
                         : '请填 operator Token；只存 sessionStorage');
  }
}

function renderCaptureAudit(rows) {
  if (!$.captureAuditBody) return;
  if (!rows || !rows.length) {
    $.captureAuditBody.innerHTML =
      '<tr><td colspan="8">—（该设备还没有按需拍照记录）</td></tr>';
    return;
  }
  $.captureAuditBody.innerHTML = rows.map((c) => {
    const state = c.display_state_cn || c.state_cn || c.state || '—';
    const quality = (c.quality && c.quality !== 'ok') ? (' · ' + c.quality_cn) : '';
    const reason = c.deny_reason || c.error ||
      ((c.quality === 'blocked' || c.quality === 'degraded') ? c.quality_cn : '—');
    const photo = c.photo_id
      ? '<a href="' + resUrl('/api/v1/photos/' + c.photo_id) +
        '" target="_blank" rel="noopener">#' +
        c.photo_id + '</a>'
      : '—';
    const perm = (c.allowed ? '允许' : '拒绝') + ' · ' + (c.auth_mode_cn || c.auth_mode || '—');
    return '<tr>' +
      '<td>' + escapeHtml(c.requested_at_str || '—') + '</td>' +
      '<td>' + escapeHtml(c.device_id || '—') + '</td>' +
      '<td><code>' + escapeHtml(c.actor || '—') + '</code></td>' +
      '<td>' + escapeHtml(perm) + '</td>' +
      '<td>' + escapeHtml(state + quality) + '</td>' +
      '<td>' + escapeHtml(c.capture_ts_str || '—') + '</td>' +
      '<td>' + photo + '</td>' +
      '<td>' + escapeHtml(reason || '—') + '</td>' +
      '</tr>';
  }).join('');
}

/** 采集审计表：随 camera tab / 主轮询节流刷新 */
async function refreshCaptureAudit() {
  if (CAPTURE.busy) return;
  CAPTURE.busy = true;
  try {
    const q = state.current
      ? '?device_id=' + encodeURIComponent(state.current) + '&limit=12'
      : '?limit=12';
    const data = await apiGet('/api/v1/captures' + q);
    renderCaptureAudit(data.captures || []);
  } catch (e) {
    if ($.captureAuditBody) {
      $.captureAuditBody.innerHTML = '<tr><td colspan="8">—（读取采集审计失败：' +
        escapeHtml(e.message) + '）</td></tr>';
    }
  } finally {
    CAPTURE.busy = false;
  }
}


/** 读取控制台的 TTL（秒）。越界直接抛，让用户看到原因而不是悄悄用默认值。 */
function readCaptureTtl() {
  const raw = parseInt(($.captureTtl && $.captureTtl.value) || '', 10);
  if (!Number.isFinite(raw)) throw new Error('TTL 必须是整数秒');
  if (raw < CAPTURE_MIN_TTL_S || raw > CAPTURE_MAX_TTL_S) {
    throw new Error('TTL 需在 ' + CAPTURE_MIN_TTL_S + '-' + CAPTURE_MAX_TTL_S +
                    ' 秒之间（板端 3 s 轮询，太短会还没领到就 timeout）');
  }
  return raw;
}

/** 读取某个保留期下拉：空 = 跟随全局策略，返回 null（JSON 里不传这个字段）。 */
function retentionFromSelect(sel) {
  const raw = (sel && sel.value) || '';
  if (!raw) return null;
  const days = parseInt(raw, 10);
  return Number.isFinite(days) ? days : null;
}

/** 读取保留期（天）。空字符串 = 跟随全局策略，返回 null（JSON 里不传这个字段）。 */
function readCaptureRetention() {
  return retentionFromSelect($.captureRetention);
}

/** 点击「立即下发抓拍指令」：建 kind=camera 任务 → 跟踪任务 → 终态后画廊自动刷新 */
async function capturePhoto() {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备：下拉来自 /api/v1/devices，板端至少上传过一次才会出现', 'error');
    return null;
  }
  if (CAPTURE.auth && CAPTURE.auth.mode === 'token' && !captureTokenValue()) {
    renderStatus('⚠ 当前是 token 模式：请在「采集权限与审计」里填 operator Token', 'error');
    return null;
  }
  let ttl, retention;
  try {
    ttl = readCaptureTtl();
    retention = readCaptureRetention();
  } catch (e) {
    renderStatus('⚠ ' + e.message, 'error');
    return null;
  }
  if ($.photoStatus) $.photoStatus.textContent = '已下发抓拍指令，等待板端领取…';
  if ($.photoBadge) {
    $.photoBadge.className = 'badge warn';
    $.photoBadge.textContent = '等待板端';
  }
  if ($.captureConsoleBadge) {
    $.captureConsoleBadge.className = 'badge warn';
    $.captureConsoleBadge.textContent = '已下发';
  }
  const task = await createTask('camera', { timeout_s: ttl, retention_days: retention });
  if (!task) {
    if ($.photoStatus) $.photoStatus.textContent = '—';
    if ($.photoBadge) {
      $.photoBadge.className = 'badge off';
      $.photoBadge.textContent = '空闲';
    }
    if ($.captureConsoleBadge) {
      $.captureConsoleBadge.className = 'badge err';
      $.captureConsoleBadge.textContent = '下发失败';
    }
    return null;
  }
  // 回显**任务行上的真实值**，而不是输入框里的：服务端去重命中时会复用老任务，
  // 此时新填的 TTL/保留期并没有生效，照抄输入框会骗人。
  const realRet = task.retention_days ? (task.retention_days + ' 天') : '全局策略';
  const realTtl = Math.round(task.expires_in_s || ttl);
  if ($.photoStatus) {
    $.photoStatus.textContent = '任务 ' + shortRid(task.request_id) +
      ' 已下发（TTL ' + realTtl + ' s · 保留 ' + realRet + '）';
  }
  if ($.captureConsoleInfo) {
    $.captureConsoleInfo.textContent = '· TTL ' + realTtl + ' s · 保留 ' + realRet;
  }
  return task;
}

/** 点击「切换本地预览」：建 kind=preview 任务（toggle），板端 applied 后即生效 */
async function togglePreview() {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备：下拉来自 /api/v1/devices，板端至少上传过一次才会出现', 'error');
    return null;
  }
  if ($.photoStatus) $.photoStatus.textContent = '已下发本地预览切换任务，等待板端领取…';
  const task = await createTask('preview');
  if (!task) {
    if ($.photoStatus) $.photoStatus.textContent = '—';
    return null;
  }
  if ($.photoStatus) {
    $.photoStatus.textContent = '任务 ' + shortRid(task.request_id) +
      ' 已下发（板端 ≤3 s 轮询领取，切换 LCD 预览）';
  }
  return task;
}

/* ------------------------------------------------------------------ *
 * 定时轮拍（服务端调度）
 *
 *  「启用」只往服务端写一份调度配置（POST /api/v1/photo-timer），真正的拍
 *  摄仍是板端领取 kind=camera 任务 —— 所以固件不参与，页面也不需要长连接。
 *  状态由主轮询节流刷新（见 poll() 里 activeTab === 'camera' 那段）。
 * ------------------------------------------------------------------ */

let timerBusy = false;

/** 读定时轮拍配置。越界直接抛，让用户看到原因而不是静默用默认值。 */
function readTimerConfig() {
  const ivRaw = parseInt(($.timerInterval && $.timerInterval.value) || '', 10);
  if (!Number.isFinite(ivRaw)) throw new Error('间隔必须是整数分钟');
  if (ivRaw < TIMER_MIN_INTERVAL_MIN || ivRaw > TIMER_MAX_INTERVAL_MIN) {
    throw new Error('间隔需在 ' + TIMER_MIN_INTERVAL_MIN + '-' +
                    TIMER_MAX_INTERVAL_MIN + ' 分钟之间');
  }
  const batchRaw = parseInt(($.timerBatch && $.timerBatch.value) || '', 10);
  if (!Number.isFinite(batchRaw)) throw new Error('本批张数必须是整数');
  if (batchRaw < TIMER_MIN_BATCH || batchRaw > TIMER_MAX_BATCH) {
    throw new Error('本批张数需在 ' + TIMER_MIN_BATCH + '-' + TIMER_MAX_BATCH + ' 之间');
  }
  // TTL 沿用上方的「指令有效期」：它就是每条定时任务的 timeout_s，
  // 两者用同一个值才不会出现「定时器以为还早、任务其实早就过期」的错位。
  return {
    interval_s: ivRaw * 60,
    batch_limit: batchRaw,
    ttl_s: readCaptureTtl(),
    retention_days: retentionFromSelect($.timerRetention),
  };
}

/** 定时器状态 → 徽章 + 状态行 + 启停按钮可用性。t 是接口返回的 timer 对象。 */
function renderPhotoTimer(t) {
  if (!t) return;
  const on = !!t.enabled;
  const has = !!t.exists;
  // 运行中也允许点「启用」：改了参数再点一次就按新配置重开一批（config_tag 变），
  // 参数没变则服务端返回 duplicate、进度原样保留 —— 两条路都不会误伤当前批次。
  if ($.timerStartBtn) $.timerStartBtn.disabled = !state.current;
  if ($.timerStopBtn) $.timerStopBtn.disabled = !on;

  if ($.timerBadge) {
    $.timerBadge.className = 'badge ' + (on ? 'ok' : 'off');
    $.timerBadge.textContent = on ? '运行中'
      : (has ? (t.stop_reason_cn || '已停止') : '未启用');
  }
  if ($.timerInfo) {
    $.timerInfo.textContent = (has && t.config_tag) ? '· ' + t.config_tag : '';
  }
  if ($.timerTtlHint && $.captureTtl) {
    $.timerTtlHint.textContent = $.captureTtl.value || String(CAPTURE_DEFAULT_TTL_S);
  }
  if (!$.timerStatus) return;
  if (!has) {
    $.timerStatus.textContent = '—';
    return;
  }
  const parts = ['已拍 ' + t.shot_count + '/' + t.batch_limit];
  if (on) {
    const nextIn = Number(t.next_due_in_s);
    if (Number.isFinite(nextIn)) {
      // 长间隔只报分钟：每天一张的定时器报「下次 86399 s」没人读得出来
      const n = Math.max(0, Math.round(nextIn));
      parts.push('下次 ' + (n >= 120 ? Math.round(n / 60) + ' 分钟' : n + ' s'));
    } else {
      parts.push('下次 —');
    }
  } else {
    parts.push(t.stop_reason_cn || '已停止');
    if (t.expires_at_str) parts.push('本批窗口止于 ' + t.expires_at_str);
  }
  if (t.skipped_count > 0) parts.push('跳过 ' + t.skipped_count + ' 拍（板端未领取）');
  if (t.last_error) parts.push('错误：' + t.last_error);
  $.timerStatus.textContent = parts.join(' · ');
}

/** 拉一次定时器状态。失败只写状态行，不影响同卡的手动抓拍。 */
async function refreshPhotoTimer() {
  if (!state.current || timerBusy) return;
  timerBusy = true;
  try {
    const data = await apiGet('/api/v1/photo-timer?device_id=' +
                              encodeURIComponent(state.current));
    renderPhotoTimer(data && data.timer);
  } catch (e) {
    if ($.timerStatus) {
      $.timerStatus.textContent = '—（读取定时器失败：' + e.message + '）';
    }
  } finally {
    timerBusy = false;
  }
}

/** 启用定时轮拍。重复提交同一份配置时服务端返回 duplicate，进度不会被清零。 */
async function startPhotoTimer() {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备：下拉来自 /api/v1/devices，板端至少上传过一次才会出现', 'error');
    return null;
  }
  if (CAPTURE.auth && CAPTURE.auth.mode === 'token' && !captureTokenValue()) {
    renderStatus('⚠ 当前是 token 模式：请在「采集权限与审计」里填 operator Token', 'error');
    return null;
  }
  let cfg;
  try {
    cfg = readTimerConfig();
  } catch (e) {
    renderStatus('⚠ ' + e.message, 'error');
    return null;
  }
  const body = {
    device_id: state.current,
    interval_s: cfg.interval_s,
    batch_limit: cfg.batch_limit,
    ttl_s: cfg.ttl_s,
  };
  if (cfg.retention_days) body.retention_days = cfg.retention_days;
  try {
    const res = await apiPost('/api/v1/photo-timer', body);
    const t = res && res.timer;
    renderPhotoTimer(t);
    renderStatus((res && res.duplicate ? '定时轮拍已在运行（配置未变，进度保留）：'
      : '已启用定时轮拍：') +
      (t ? ('每 ' + t.interval_min + ' 分钟一张，本批 ' + t.batch_limit + ' 张') : ''),
      'info');
    return t;
  } catch (e) {
    renderStatus('⚠ 启用定时轮拍失败：' + e.message, 'error');
    return null;
  }
}

/** 停止定时轮拍。已经下发的任务仍会执行完（停止只影响后续拍次）。 */
async function stopPhotoTimer() {
  if (!state.current) return null;
  try {
    const res = await apiPost('/api/v1/photo-timer/stop',
                              { device_id: state.current });
    renderPhotoTimer(res && res.timer);
    renderStatus(res && res.stopped
      ? '已停止定时轮拍（已下发的任务仍会执行完，画廊会补上最后一张）'
      : '定时轮拍本来就没在运行', 'info');
    return res;
  } catch (e) {
    renderStatus('⚠ 停止定时轮拍失败：' + e.message, 'error');
    return null;
  }
}

/* 画廊当前加载条数与所属设备：点「加载更多」按页增加，切设备时归位到第一页 */
let galleryShown = PHOTO_LIMIT;
let galleryDevice = '';

/** 画廊：拉该设备最近 galleryShown 张照片并渲染（失败只在卡片内提示，不影响主面板） */
async function refreshGallery() {
  const grid = $.photoGrid;
  if (!grid) return;
  if (!state.current) {
    grid.innerHTML = '<div class="photo-empty">—（请先选择设备）</div>';
    if ($.photoInfo) $.photoInfo.textContent = '· 未选择设备';
    if ($.photoMore) $.photoMore.hidden = true;
    return;
  }
  if (galleryDevice !== state.current) {
    galleryDevice = state.current;
    galleryShown = PHOTO_LIMIT;
  }
  const want = Math.min(galleryShown, PHOTO_MAX_SHOWN);
  let data;
  try {
    data = await apiGet('/api/v1/photos?device_id=' + encodeURIComponent(state.current) +
                        '&limit=' + want);
  } catch (e) {
    grid.innerHTML = '<div class="photo-empty">—（照片列表查询失败：' + e.message + '）</div>';
    return;
  }
  const list = (data && data.photos) || [];

  // 视觉结果按 photo_id 与照片对齐（缩略图右上角角标）。推理没开、模型没装、接口
  // 报错都只是「没有角标」，绝不能影响画廊本体 —— 照片才是用户来看的东西。
  let vmap = {};
  try {
    const v = await apiGet('/api/v1/vision/results?device_id=' +
                           encodeURIComponent(state.current) + '&limit=' +
                           Math.min(want, VISION_BADGE_MAX));
    for (const r of ((v && v.results) || [])) vmap[r.photo_id] = r;
  } catch (e) { /* 静默降级 */ }
  // rowsTotal = 有效照片 + 已清理墓碑行（列表按 id 倒序返回两者，翻页要算上墓碑）
  const rowsTotal = (data.total ?? 0) + (data.purged_total ?? 0);
  const hasMore = (typeof data.has_more === 'boolean')
    ? data.has_more : (list.length < rowsTotal);
  if ($.photoMore) {
    if (!list.length || !hasMore) {
      $.photoMore.hidden = true;
      $.photoMore.disabled = false;
    } else if (galleryShown >= PHOTO_MAX_SHOWN) {
      $.photoMore.hidden = false;
      $.photoMore.disabled = true;
      $.photoMore.textContent = '已显示最近 ' + list.length + ' 条（单次上限 ' + PHOTO_MAX_SHOWN + ' 条）';
    } else {
      $.photoMore.hidden = false;
      $.photoMore.disabled = false;
      $.photoMore.textContent = '加载更多（已显示 ' + list.length + ' / ' + rowsTotal + ' 条）';
    }
  }
  if ($.photoInfo) {
    // total 只数**有效**照片，list 里还包含已清理的墓碑行 —— 两者可能不等。
    // 直接写「共 total 张（显示 list 张）」会出现「共 1 张（显示 2 张）」的自相矛盾，
    // 所以前缀写「N 张有效」，并在括号里说明列表含墓碑。
    const total = data.total ?? 0;
    let info = '· ' + state.current + ' · 共 ' + total + ' 张有效';
    info += '（显示最近 ' + list.length + ' 张' +
      (list.length > total ? '，含已清理记录' : '') + '）';
    // 保留策略由服务端下发（SENSOR_PHOTO_RETENTION_DAYS / MIN_KEEP），页面不写死数字
    const ret = data && data.retention;
    if (ret && ret.enabled) {
      // 必须分两段说清楚，不能写成「保留 7 天（超期自动失效）」：第一段（保留期）
      // 还要求「同设备已有足够多更新照片」才触发，照片少的时候一直不会清；第二段
      // （硬上限）才是无条件失效。只写第一段会让人以为「7 天一定没了」。
      info += ' · 保留 ' + ret.retention_days + ' 天';
      if (ret.min_keep_per_device > 0) {
        info += '（同设备有 ' + ret.min_keep_per_device +
          ' 张更新的照片后才失效，不足时不会被自动清掉）';
      } else {
        info += '（到期即失效，不限张数）';
      }
      if (ret.max_age_days > 0) {
        info += ' · 超 ' + ret.max_age_days + ' 天无条件失效（不看张数）';
      }
    } else if (ret && !ret.enabled) {
      info += ' · 自动清理已关闭';
    }
    if (data.purged_total > 0) {
      info += ' · ' + data.purged_total + ' 张已自动清理（仅留历史与哈希）';
    }
    $.photoInfo.textContent = info;
    // 控制台的「跟随全局策略」提示跟着服务端实际配置走，页面不写死 7 天
    if ($.captureRetentionGlobal && ret && ret.enabled) {
      $.captureRetentionGlobal.textContent = ret.retention_days;
    }
  }
  if ($.photoBadge) {
    $.photoBadge.className = 'badge ' + (list.length ? 'ok' : 'off');
    $.photoBadge.textContent = list.length ? (list.length + ' 张') : '暂无照片';
  }
  if (!list.length) {
    grid.dataset.sig = '';
    grid.innerHTML = '<div class="photo-empty">—（该设备还没有照片，点上方「立即下发抓拍指令」触发板端拍摄）</div>';
    return;
  }
  // 内容签名去抖：定时轮拍让本函数每 ≈4 s 被调一次，照片没变就不该重建 DOM ——
  // 重建会让 <img> 重新请求（服务端 no-store），缩略图肉眼可见地闪一下。
  // 签名含 id / 墓碑状态 / 视觉角标，任一变化才重画。
  const sig = list.map((p) => p.id + (p.purged ? 'p' : '') +
                               (vmap[p.id] ? 'v' : '')).join(',');
  if (grid.dataset.sig === sig) return;
  grid.dataset.sig = sig;
  const frag = document.createDocumentFragment();
  for (const p of list) frag.appendChild(photoCard(p, vmap[p.id]));
  grid.innerHTML = '';
  grid.appendChild(frag);
}

/** 卡片标题里的拍摄时刻只留 HH:MM:SS（完整时间放 title），给字段区省宽度。 */
function shortClock(value) {
  if (!value) return '—';
  const text = String(value);
  const space = text.indexOf(' ');
  return space >= 0 ? text.slice(space + 1) : text;
}

/** 单张照片卡片：缩略图 + 标题/状态徽章 + 尺寸/大小/拍摄/来源 + sha256 校验。
 *  失效墓碑（p.purged）没有字节可显示：占位卡写明「配额到期已清除原图」，
 *  元数据与哈希仍照常展示 —— 这正是「完整性检验」在失效场景下的意义。 */
function photoCard(p, vision) {
  const url = resUrl(p.url || ('/api/v1/photos/' + p.id));
  const wrap = document.createElement('div');
  wrap.className = 'photo-card';
  wrap.dataset.photoId = p.id;

  let img = null;
  if (p.purged) {
    const dead = document.createElement('div');
    dead.className = 'photo-purged-box';
    const title = document.createElement('b');
    title.textContent = '配额到期已清除原图';
    const sub = document.createElement('span');
    sub.textContent = '元数据与哈希完整保留';
    dead.appendChild(title);
    dead.appendChild(sub);
    dead.title = '保留策略已删除 JPEG 字节，仅留元数据历史';
    wrap.appendChild(dead);
  } else {
    img = document.createElement('img');
    // 服务端已带 Cache-Control: no-store；加时间戳兜底，避免删后重建同 id 时命中浏览器缓存
    img.src = url + '?t=' + Date.now();
    img.alt = 'photo #' + p.id;
    img.title = '点击查看原图';
    img.addEventListener('click', () => window.open(url, '_blank', 'noopener'));
  }

  if (vision) {
    const badge = document.createElement('div');
    badge.className = 'vision-badge ' + visionBadgeClass(vision);
    badge.textContent = visionBadgeText(vision);
    badge.title = (vision.feedback && vision.feedback.text) || '';
    wrap.appendChild(badge);
  }

  const body = document.createElement('div');
  body.className = 'photo-body';

  const head = document.createElement('div');
  head.className = 'photo-head';
  const title = document.createElement('span');
  title.className = 'photo-title';
  title.textContent = (p.origin || 'device') + '-' + p.id;
  title.title = p.request_id ? ('任务 ' + p.request_id) : '直接上传（无任务号）';
  const state = document.createElement('span');
  state.className = 'photo-state ' + (p.purged ? 'purged' : 'ok');
  state.textContent = p.purged ? '已自动清理' : '已入库';
  head.appendChild(title);
  head.appendChild(state);
  body.appendChild(head);

  const fields = document.createElement('dl');
  fields.className = 'photo-fields';
  const rows = [
    ['尺寸', (p.width ?? '?') + '×' + (p.height ?? '?'), null],
    ['大小', (p.size_kb ?? '—') + ' KB', null],
    ['拍摄', shortClock(p.ts_ms_str || p.received_at_str),
      p.ts_ms_str || p.received_at_str || ''],
    ['来源', p.origin || 'device', p.origin_cn || ''],
  ];
  for (const [key, value, hint] of rows) {
    const box = document.createElement('div');
    const dt = document.createElement('dt');
    dt.textContent = key;
    const dd = document.createElement('dd');
    dd.textContent = value;
    if (hint) dd.title = hint;
    box.appendChild(dt);
    box.appendChild(dd);
    fields.appendChild(box);
  }
  body.appendChild(fields);

  // 完整性行：入库 sha256 前 12 位 + 一键重算。校验结果写在同一行的 span 里，
  // 不弹窗、不打断浏览 —— 它是一张图的状态，不是一次全局操作。
  const hashRow = document.createElement('div');
  hashRow.className = 'photo-hash';
  const code = document.createElement('code');
  code.textContent = 'sha256 ' + (p.sha256_short || '—');
  code.title = p.sha256 || '入库时未记录哈希（首次校验会自动补算）';
  hashRow.appendChild(code);
  const verdict = document.createElement('span');
  verdict.className = 'photo-verify';
  hashRow.appendChild(verdict);
  if (!p.purged) {
    const verifyBtn = document.createElement('button');
    verifyBtn.type = 'button';
    verifyBtn.textContent = '校验';
    verifyBtn.title = 'GET /api/v1/photos/' + p.id + '/verify（重读磁盘并重算 sha256）';
    verifyBtn.addEventListener('click', () => verifyPhoto(p.id, verdict, verifyBtn));
    hashRow.appendChild(verifyBtn);
  } else {
    verdict.textContent = '哈希保留';
  }
  body.appendChild(hashRow);

  // note 是**上报方可控的自由文本**：只走 textContent，绝不拼 innerHTML。
  if (p.note) {
    const note = document.createElement('div');
    note.className = 'photo-note';
    note.textContent = '备注：' + p.note;
    note.title = p.note;
    body.appendChild(note);
  }

  const actions = document.createElement('div');
  actions.className = 'photo-actions';
  if (img) {
    const openBtn = document.createElement('button');
    openBtn.type = 'button';
    openBtn.textContent = '原图';
    openBtn.addEventListener('click', () => window.open(url, '_blank', 'noopener'));
    actions.appendChild(openBtn);
  }
  const delBtn = document.createElement('button');
  delBtn.type = 'button';
  delBtn.textContent = p.purged ? '彻底删除' : '删除';
  delBtn.title = 'DELETE /api/v1/photos/' + p.id +
    (p.purged ? '（抹掉失效历史行）' : '（同时删除数据库记录与磁盘 JPEG）');
  delBtn.addEventListener('click', () => deletePhoto(p.id, p.purged));
  actions.appendChild(delBtn);
  body.appendChild(actions);

  if (img) wrap.appendChild(img);
  wrap.appendChild(body);
  return wrap;
}

/** 核验一张照片：服务端重读磁盘、重算 sha256 并与入库值比对。
 *  口径由接口的 code 决定：OK / BACKFILLED / MISMATCH / PURGED / FILE_MISSING。 */
async function verifyPhoto(photoId, verdictEl, btn) {
  if (btn) btn.disabled = true;
  verdictEl.className = 'photo-verify';
  verdictEl.textContent = '校验中…';
  verdictEl.title = '';
  try {
    const r = await apiGet('/api/v1/photos/' + photoId + '/verify');
    if (r.ok) {
      verdictEl.textContent = (r.code === 'BACKFILLED') ? '已补算 ✓' : '一致 ✓';
      verdictEl.title = 'stored=' + (r.stored || '—') +
        '\ncomputed=' + (r.computed || '—') +
        '\nbytes=' + (r.file_bytes ?? r.bytes ?? '—');
    } else if (r.code === 'PURGED') {
      verdictEl.textContent = '字节已清理';
    } else {
      verdictEl.className = 'photo-verify bad';
      verdictEl.textContent = (r.code === 'MISMATCH') ? '不一致 ✗' : '无法校验';
      verdictEl.title = r.error || r.code || '';
    }
  } catch (e) {
    verdictEl.className = 'photo-verify bad';
    verdictEl.textContent = '校验失败';
    verdictEl.title = e.message;
  } finally {
    if (btn) btn.disabled = false;
  }
}

/** 删除一张照片：确认 → DELETE → 重新拉画廊（无论成功失败都重拉，避免界面与库不一致） */
async function deletePhoto(photoId, purged) {
  const ok = window.confirm(purged
    ? '确定彻底删除失效记录 #' + photoId + '？元数据历史也将抹掉，不可恢复。'
    : '确定删除照片 #' + photoId +
      '？服务端会同时删除数据库记录与磁盘 JPEG 文件，不可恢复。');
  if (!ok) return;
  try {
    const res = await apiDelete('/api/v1/photos/' + photoId);
    renderStatus('已删除照片 #' + photoId +
                 (res && res.file_deleted === false ? '（磁盘文件此前已不存在）' : ''),
                 'info');
  } catch (e) {
    renderStatus('⚠ 删除照片 #' + photoId + ' 失败：' + e.message, 'error');
  }
  refreshGallery();
}

/* ======================================================================
 * 视觉推理（第 8 周）：照片 → 标签/分数/拒识 → 可理解反馈 → 人工纠正/重拍
 *
 * 数据来源：
 *   GET  /api/v1/vision/results?device_id=&limit=   结果列表（含一句人话 feedback）
 *   GET  /api/v1/vision/summary?device_id=          四类计数 / 混淆矩阵 / 高分误判率
 *   POST /api/v1/vision/results/{id}/feedback       人工纠正（一张照片只留最新一条）
 *   POST /api/v1/vision/recapture                   重拍（建 kind=camera 任务）
 *
 * 四类样例的口径（页面与 docs/vision_week8.md 必须一致）：
 *   normal   decision=ok      模型有把握
 *   low      decision=low     分数落在 0.55~0.75，提示建议重拍
 *   wrong    人工 verdict=wrong（模型答错，正确答案在 corrected_label 里）
 *   unknown  decision=rejected（拒识，模型自己说不知道）
 * ==================================================================== */

// visionState 声明在文件靠上处（poll 会在脚本求值完成前就引用它，见那里的注释）。

const VISION_BUCKETS = [
  { key: 'all', name: '全部' },
  { key: 'normal', name: '正常' },
  { key: 'low', name: '低分' },
  { key: 'wrong', name: '错误' },
  { key: 'unknown', name: '未知' },
];

/** 角标配色：遮挡最红，其次低分，拒识灰，可用绿 */
function visionBadgeClass(v) {
  if (!v || v.decision === 'rejected') return 'rejected';
  if (v.label === 'blocked') return 'blocked';
  if (v.decision === 'low') return 'low';
  return 'ok';
}

/** 角标文案：遮挡/不可用/可用 + 百分数；拒识只说「未知」，不给标签 */
function visionBadgeText(v) {
  if (!v) return '';
  if (v.decision === 'rejected') return '未知';
  const name = ({ clear: '可用', blocked: '遮挡', degraded: '不可用' })[v.label] || v.label || '?';
  const pct = (v.score_pct != null) ? v.score_pct : Math.round((v.score || 0) * 100);
  return name + ' ' + pct + '%';
}

/** 一条结果归到哪一类样例；wrong 优先（人工判错的即使分数高也算错误） */
function visionBucketOf(r) {
  if (r.human && r.human.verdict === 'wrong') return 'wrong';
  if (r.decision === 'rejected') return 'unknown';
  if (r.decision === 'low') return 'low';
  return 'normal';
}

/* ------------------------------------------------------------------ *
 *  第 9 周：视觉主动询问（服务端登记 → 人确认/忽略 → 收口）
 *
 *  询问本体就是一条 kind=vision_* 的 event，所以这里不新造状态机：
 *  GET /vision/inquiries 拿「询问 + 照片上下文」，响应仍打 /events/respond。
 *  confirm 会附带一条 camera 重拍任务，拿到后交给 watchTask() 跟到板端拍完。
 * ------------------------------------------------------------------ */

/** 询问状态 → 角标配色：待处理最红（要人做决定），已回应黄，终态灰/绿 */
function askBadgeClass(ev) {
  if (ev.status === 'pending') return 'err';
  if (ev.status === 'ack') return 'warn';
  return ev.status === 'completed' ? 'ok' : 'off';
}

/** 策略行：让人知道「为什么只有一条」——冷却与去重是刻意的，不是漏报 */
function renderVisionAskPolicy(data) {
  const box = el('visionAskPolicy');
  if (!box) return;
  if (!data) { box.textContent = '—（询问策略未知）'; return; }
  const s = (visionState.summary && visionState.summary.inquiries) || {};
  box.innerHTML = data.enabled === false
    ? '<span class="warn">主动询问已关闭（SENSOR_VISION_INQUIRY=0）：视觉结果照常出，只是不再登记询问</span>'
    : '待处理 <b>' + (data.pending || 0) + '</b> 条 · 累计 <b>' + (s.total || 0) +
      '</b> 条（确认 ' + (s.confirmed || 0) + ' · 忽略 ' + (s.ignored || 0) +
      ' · 无人处理 ' + (s.unanswered || 0) + '）' +
      '<br>冷却 <b>' + (data.cooldown_s ?? '—') + ' s</b> · 有效期 <b>' +
      (data.ttl_s ?? '—') + ' s</b> · 同类型未终态不再催';
}

/** 询问队列：未终态排前面（要人做决定），终态按时间倒序跟在后面 */
function renderVisionAsks() {
  const box = el('visionAskList');
  if (!box) return;
  const list = visionState.asks || [];
  if (!list.length) {
    box.innerHTML = '<div class="photo-empty">—（还没有主动询问：拍一张遮挡或模糊的照片就会出现在这里）</div>';
    return;
  }
  const open = list.filter((e) => !e.terminal);
  const closed = list.filter((e) => e.terminal);
  box.innerHTML = '';
  for (const ev of open.concat(closed)) {
    const item = document.createElement('div');
    item.className = 'vision-ask ' + (ev.terminal ? 'closed' : ev.status);

    if (ev.photo_url && !ev.photo_purged) {
      const img = document.createElement('img');
      img.src = resUrl(ev.photo_url);
      img.alt = 'photo #' + ev.photo_id;
      img.title = '点击查看原图';
      img.addEventListener('click', () => window.open(resUrl(ev.photo_url), '_blank', 'noopener'));
      item.appendChild(img);
    }

    const body = document.createElement('div');
    body.className = 'vision-ask-body';

    const head = document.createElement('div');
    head.className = 'vision-ask-head';
    const chip = document.createElement('span');
    chip.className = 'vision-chip ' + (ev.label === 'blocked' ? 'blocked'
      : ev.decision === 'rejected' ? 'rejected' : 'low');
    chip.textContent = ev.kind_cn || ev.kind;
    head.appendChild(chip);
    const badge = document.createElement('span');
    badge.className = 'badge ' + askBadgeClass(ev);
    badge.textContent = ev.status_cn;
    head.appendChild(badge);
    const pid = document.createElement('span');
    pid.className = 'vision-ask-meta';
    pid.textContent = '照片 #' + ev.photo_id +
      (ev.score_pct == null ? '' : ' · 置信度 ' + ev.score_pct + '%') +
      (ev.photo_purged ? ' · 照片已失效' : '');
    head.appendChild(pid);
    body.appendChild(head);

    const text = document.createElement('p');
    text.className = 'vision-ask-text';
    text.textContent = ev.note || '—';
    body.appendChild(text);

    const meta = document.createElement('p');
    meta.className = 'vision-ask-meta';
    meta.textContent = '登记 ' + (ev.created_at_str || '—') +
      (ev.terminal
        ? ' · 收口 ' + (ev.closed_at_str || '—') +
          '（' + (VISION_ASK_ACTION_CN[ev.response] || ev.response || '无人处理') + '）'
        : ' · ' + (ev.ttl_left_s > 0 ? ev.ttl_left_s.toFixed(0) + ' s 后过期' : '已过期'));
    body.appendChild(meta);

    if (!ev.terminal) {
      const acts = document.createElement('div');
      acts.className = 'vision-ask-actions';
      for (const action of ['confirm', 'cancel', 'accept']) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = VISION_ASK_ACTION_CN[action];
        if (action === 'confirm') btn.className = 'primary';
        btn.addEventListener('click', () => askRespond(ev.request_id, action));
        acts.appendChild(btn);
      }
      body.appendChild(acts);
    }
    item.appendChild(body);
    box.appendChild(item);
  }
}

function renderVisionAskHistory(list) {
  const tb = el('visionAskHistoryBody');
  if (!tb) return;
  if (!list.length) {
    tb.innerHTML = '<tr><td colspan="6">—（该设备还没有主动询问）</td></tr>';
    return;
  }
  tb.innerHTML = '';
  for (const ev of list) {
    const tr = document.createElement('tr');
    const cells = [
      ev.created_at_str || '—',
      ev.kind_cn || ev.kind,
      '#' + ev.photo_id,
      ev.status_cn,
      VISION_ASK_ACTION_CN[ev.response] || ev.response || '—',
      ev.closed_at_str || '—',
    ];
    for (const c of cells) {
      const td = document.createElement('td');
      td.textContent = c;
      tr.appendChild(td);
    }
    tb.appendChild(tr);
  }
}

/* ------------------------------------------------------------------ *
 * 视觉询问的全局信号（第 9 周补）
 *
 * 为什么要有这一块：询问原先只在 #tab=vision 激活时才被查询
 * （refreshVision → refreshVisionInquiries），人停在别的分区就是「瞎」的 ——
 * 板端在问，页面不知道。下面把「有没有人等我回答」提到主轮询里，与分区无关：
 *   · 3 s 节流（INQUIRY_SIGNAL_MS），不跟 800 ms 主轮询同频；
 *   · 查 active=1&limit=3，pending 用服务端全量 COUNT（不受 limit 截断）；
 *   · 一份数据同时驱动三处：tab 角标、顶部横幅、可选播报。
 * 不做的事：不弹模态框、不自动切页、不抢焦点 —— 提示不能打断正在做的事。
 * ------------------------------------------------------------------ */

function inquiryLabelCn(q) {
  return (q && (q.label_text || INQUIRY_LABEL_CN[q.label] || q.kind_cn)) || '画面异常';
}

/** 剩余 TTL：服务端给了 expires_at（epoch 秒），本地算，免得每秒重拉接口 */
function inquiryTtlText(q) {
  const left = Math.round((Number(q && q.expires_at) || 0) - Date.now() / 1000);
  if (!Number.isFinite(left) || left <= 0) return '已到期';
  const m = Math.floor(left / 60);
  const s = left % 60;
  return m ? (m + ' 分 ' + String(s).padStart(2, '0') + ' 秒') : (s + ' 秒');
}

/** 分区按钮上的角标：不依赖任何面板，切到哪一页都看得见 */
function renderInquiryBadge() {
  const btn = el('tab-vision');
  if (!btn) return;
  let dot = btn.querySelector('.tab-badge');
  const n = INQUIRY_SIGNAL.pending || 0;
  if (n <= 0) { if (dot) dot.remove(); return; }
  if (!dot) {
    dot = document.createElement('span');
    dot.className = 'tab-badge';
    btn.appendChild(dot);
  }
  dot.textContent = n > 99 ? '99+' : String(n);
  dot.title = n + ' 条视觉询问待处理';
}

function renderInquiryBanner() {
  const box = el('inquiryBanner');
  const txt = el('inquiryBannerText');
  if (!box || !txt) return;
  const q = INQUIRY_SIGNAL.top;
  const show = !!(q && q.status === 'pending' &&
                  q.request_id !== INQUIRY_SIGNAL.dismissed);
  box.classList.toggle('hidden', !show);
  if (!show) { txt.textContent = '—'; return; }
  // 拒识 / 镜头被遮挡用红色：这两种情况重拍也未必有把握，人得先去现场看一眼
  box.classList.toggle('sev-err', q.decision === 'rejected' || q.label === 'blocked');
  txt.textContent = '';
  const head = document.createElement('b');
  head.textContent = inquiryLabelCn(q);
  txt.appendChild(head);
  const rest = document.createElement('span');
  rest.append(' · 照片 #' + (q.photo_id == null ? '—' : q.photo_id) + ' · 剩 ');
  const ttl = document.createElement('span');
  ttl.id = 'inquiryTtl';
  ttl.textContent = inquiryTtlText(q);
  rest.appendChild(ttl);
  if (q.note) rest.append(' · ' + q.note);
  txt.appendChild(rest);
}

/** 系统里有没有中文语音包：没有就别播，否则会用英文音色硬念中文 */
function inquiryPickVoice() {
  if (!window.speechSynthesis) return '';
  const list = window.speechSynthesis.getVoices() || [];
  const zh = list.filter((v) => /^zh([-_]|$)/i.test(v.lang || ''));
  const pick = zh.find((v) => v.localService) || zh[0];
  return pick ? (pick.name || 'zh') : '';
}

function inquiryAnnounce(q) {
  INQUIRY_SIGNAL.spoken = q.request_id;   // 先记账：没开播报也算"处理过这条"
  if (!INQUIRY_SIGNAL.speak) return;
  if (!INQUIRY_SIGNAL.voice) INQUIRY_SIGNAL.voice = inquiryPickVoice();
  if (!INQUIRY_SIGNAL.voice) {
    console.warn('[inquiry] 系统没有中文语音包，跳过播报（横幅与角标不受影响）');
    return;
  }
  voiceSpeak(inquiryLabelCn(q) + '，照片 ' + q.photo_id + '，要重拍吗？');
}

/** 播报开关；quiet=true 用于恢复上次设置，不弹状态条 */
function inquirySpeakEnable(on, quiet) {
  INQUIRY_SIGNAL.speak = !!on;
  if (INQUIRY_SIGNAL.speak) {
    INQUIRY_SIGNAL.voice = inquiryPickVoice();
    if (!INQUIRY_SIGNAL.voice && !quiet) {
      renderStatus('⚠ 系统没有中文语音包，询问仍会显示横幅与角标，只是不播报', 'error');
    }
  }
  const box = el('inquirySpeakToggle');
  if (box) box.checked = INQUIRY_SIGNAL.speak;
  try {
    window.localStorage.setItem('imu_web_inquiry_speak', INQUIRY_SIGNAL.speak ? '1' : '0');
  } catch (e) { /* 隐私模式忽略 */ }
}

async function refreshInquirySignal(force) {
  const now = Date.now();
  if (!force && now - INQUIRY_SIGNAL.at < INQUIRY_SIGNAL_MS) return;
  INQUIRY_SIGNAL.at = now;
  let data;
  try {
    // 不带 device_id：切设备不该让提示消失（询问属于这台机器上的任意设备）
    data = await apiGet('/api/v1/vision/inquiries?active=1&limit=3');
  } catch (e) {
    return;   // 提示是增强能力：查不到就静默，不打断主轮询
  }
  const list = (data && data.inquiries) || [];
  const prevRid = INQUIRY_SIGNAL.top ? INQUIRY_SIGNAL.top.request_id : '';
  // active=1 同时包含 pending 与 ack（已受理），横幅只催 pending；
  // 取 3 条而不是 1 条，避免最新那条恰好是 ack 时把真正的 pending 挡在后面。
  const top = list.find((x) => x && x.status === 'pending') || null;
  INQUIRY_SIGNAL.pending = Number(data && data.pending) || 0;
  INQUIRY_SIGNAL.top = top;
  if (!top) INQUIRY_SIGNAL.dismissed = '';   // 上一条收口了，收起记忆跟着清
  renderInquiryBadge();
  renderInquiryBanner();
  if (top && top.request_id !== prevRid && top.request_id !== INQUIRY_SIGNAL.spoken) {
    inquiryAnnounce(top);
  }
}

/** 拉询问队列。自带 try/catch：询问接口挂了不该把结果表一起清空。 */
async function refreshVisionInquiries() {
  const badge = el('visionAskBadge');
  if (!state.current) {
    visionState.asks = [];
    renderVisionAsks();
    renderVisionAskHistory([]);
    renderVisionAskPolicy(null);
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    return;
  }
  let data;
  try {
    data = await apiGet('/api/v1/vision/inquiries?device_id=' +
                        encodeURIComponent(state.current) +
                        '&limit=' + VISION_ASK_LIMIT);
  } catch (e) {
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    const box = el('visionAskList');
    if (box) box.innerHTML = '<div class="photo-empty">—（询问查询失败：' + e.message + '）</div>';
    return;
  }
  visionState.asks = (data && data.inquiries) || [];
  /* 同 refreshEvents：total 缺失时不要拿 list.length 冒充总数（恒等于 limit）。 */
  const total = (data && typeof data.total === 'number') ? data.total : null;
  visionState.askPolicy = data || null;
  renderVisionAsks();
  renderVisionAskHistory(visionState.asks);
  renderVisionAskPolicy(data);
  setTableCaption('visionAskCaption', visionState.asks.length, total,
                  '按登记时间倒序', total === null ? '服务端未重启，暂无总数' : '');
  if (badge) {
    const pending = (data && data.pending) || 0;
    badge.className = 'badge ' + (pending > 0 ? 'err' : (visionState.asks.length ? 'ok' : 'off'));
    badge.textContent = pending > 0 ? pending + ' 条待处理'
      : (total ? '共 ' + total + ' 条'
               : (visionState.asks.length ? '最近 ' + visionState.asks.length + ' 条' : '无询问'));
  }
}

/** 回答一条询问：confirm 会附带重拍任务，拿到后跟到板端拍完。
 *  opts.confirmed=true 表示调用方已经确认过（横幅自己弹过 confirm），不再重复问。 */
async function askRespond(rid, action, opts) {
  if (action === 'cancel' && !(opts && opts.confirmed) &&
      !window.confirm('忽略这条询问？\n镜头问题不会因此消失，冷却期过后判出同样问题会再问一次。')) {
    return;
  }
  try {
    const res = await apiPost('/api/v1/events/respond',
                              { request_id: rid, action: action, by: 'web' });
    const task = res && res.recapture_task;
    renderStatus('已' + (VISION_ASK_ACTION_CN[action] || action) +
                 (task ? '，重拍任务 ' + shortRid(task.request_id) + ' 已下发（板端 ≤3 s 领取）'
                       : '：' + new Date().toLocaleTimeString('zh-CN', { hour12: false })),
                 'info');
    if (task && task.request_id) watchTask(task.request_id);
    await refreshVision();
    refreshGallery();
  } catch (e) {
    renderStatus('⚠ 回答询问失败：' + e.message, 'error');
  }
}

/** 拉一次结果 + 汇总，然后整块重画（数据量小，全量重画比局部增量更好维护） */
async function refreshVision() {
  const wrap = el('visionTableWrap');
  const badge = el('visionBadge');
  if (!state.current) {
    if (wrap) wrap.innerHTML = '<div class="photo-empty">—（请先选择设备）</div>';
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    await refreshVisionInquiries();
    return;
  }
  let data, summary;
  try {
    const q = '?device_id=' + encodeURIComponent(state.current) + '&limit=' + VISION_LIMIT;
    [data, summary] = await Promise.all([
      apiGet('/api/v1/vision/results' + q),
      apiGet('/api/v1/vision/summary?device_id=' + encodeURIComponent(state.current)),
    ]);
  } catch (e) {
    if (wrap) wrap.innerHTML = '<div class="photo-empty">—（视觉结果查询失败：' + e.message + '）</div>';
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    return;
  }
  visionState.rows = (data && data.results) || [];
  visionState.summary = summary || null;
  visionState.device = state.current;      // poll 用它判断「设备变了才重拉」
  const policy = (data && data.policy) || (summary && summary.policy) || {};
  if (badge) {
    const ready = policy.available !== false;
    badge.className = 'badge ' + (ready ? 'ok' : 'off');
    badge.textContent = ready
      ? (visionState.rows.length + ' 条结果')
      : '模型未就绪';
  }
  const info = el('visionInfo');
  if (info) {
    const loc = policy.runtime_location_cn || '近端边缘主机（电脑）';
    const accept = policy.acceptance_note || '近端边缘验证，目标设备验收待补';
    info.textContent = policy.available === false
      ? '· 推理未启用：' + (policy.reason || '模型文件缺失') +
        ' · 运行位置 ' + loc + '（' + accept + '）'
      : '· 运行位置 ' + loc + '（' + accept + '） · 模型 ' +
        (policy.model_version || '—') + ' · 后端 ' + (policy.backend || '—') +
        ' · 版本随每次推理写入结果，换模型不影响旧行';
  }
  const th = policy.thresholds || {};
  if (el('visionThOk')) el('visionThOk').textContent = th.ok ?? '0.75';
  if (el('visionThLow')) el('visionThLow').textContent = th.low ?? '0.55';

  renderVisionSummary(summary || {});
  renderVisionBuckets();
  renderVisionTable();
  // 询问卡片要用 summary.inquiries 的累计计数，所以放在汇总落进 visionState 之后
  await refreshVisionInquiries();
}

/** 汇总条：四类计数 + 人工复核准确率 + 高分误判率（第 8 周的核心结论） */
function renderVisionSummary(s) {
  const box = el('visionSummary');
  if (!box) return;
  if (!s || !s.total) {
    box.innerHTML = '—（还没有推理结果：先在「摄像头」拍一张照片，入库后会自动推理）';
    return;
  }
  const dec = s.by_decision || {};
  const rev = s.review || {};
  const high = s.high_confidence || {};
  const pct = (x) => (x == null ? '—' : (x * 100).toFixed(1) + '%');
  let html = '共 <b>' + s.total + '</b> 条结果：' +
    '有把握 <b>' + (dec.ok || 0) + '</b> · ' +
    '低分 <b>' + (dec.low || 0) + '</b> · ' +
    '拒识/未知 <b>' + (dec.rejected || 0) + '</b>';
  html += '<br>人工复核 <b>' + (rev.reviewed || 0) + '</b> 条：' +
    '判对 ' + (rev.correct || 0) + ' · 判错 ' + (rev.wrong || 0) +
    ' · 也判断不了 ' + (rev.unknown || 0) +
    '（复核准确率 <b>' + pct(rev.accuracy) + '</b>）';
  if (high && high.total) {
    const cls = (high.wrong_rate || 0) > 0.1 ? 'warn' : '';
    html += '<br><span class="' + cls + '">高分误判率 <b>' + pct(high.wrong_rate) +
      '</b>（' + high.wrong + '/' + high.total + '，只统计模型给了 ok 档、人工判错的）</span>';
  } else {
    html += '<br><span class="warn">高分误判率 —（还没有「ok 档 + 人工复核」的样本）</span>';
  }
  box.innerHTML = html;
}

/** 四类样例切换条；计数来自汇总（不是当前这 50 条），避免翻页后数字跳变 */
function renderVisionBuckets() {
  const box = el('visionBuckets');
  if (!box) return;
  const s = visionState.summary || {};
  const dec = s.by_decision || {};
  const rev = s.review || {};
  const counts = {
    all: s.total || 0,
    normal: dec.ok || 0,
    low: dec.low || 0,
    wrong: rev.wrong || 0,
    unknown: dec.rejected || 0,
  };
  box.innerHTML = '';
  for (const b of VISION_BUCKETS) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'vision-bucket' + (visionState.filter === b.key ? ' active' : '');
    btn.innerHTML = b.name + ' <b>' + (counts[b.key] || 0) + '</b>';
    btn.addEventListener('click', () => {
      visionState.filter = b.key;
      renderVisionBuckets();
      renderVisionTable();
    });
    box.appendChild(btn);
  }
}

/** 结果表：缩略图 / 判定 / 场景 / 版本 / 人工反馈 / 操作 */
function renderVisionTable() {
  const wrap = el('visionTableWrap');
  if (!wrap) return;
  const rows = visionState.rows.filter((r) =>
    visionState.filter === 'all' ? true : visionBucketOf(r) === visionState.filter);
  if (!rows.length) {
    wrap.innerHTML = '<div class="photo-empty">—（这一类还没有样本）</div>';
    return;
  }
  const table = document.createElement('table');
  table.className = 'vision-table';
  const thead = document.createElement('thead');
  thead.innerHTML = '<tr><th>照片</th><th>判定</th><th>场景</th><th>模型版本</th>' +
    '<th>结论</th><th>人工反馈</th><th>询问</th><th>操作</th></tr>';
  table.appendChild(thead);
  const tbody = document.createElement('tbody');

  for (const r of rows) {
    const tr = document.createElement('tr');

    const tdImg = document.createElement('td');
    const img = document.createElement('img');
    img.src = resUrl(r.photo_url);
    img.alt = 'photo #' + r.photo_id;
    img.title = '点击查看原图';
    img.addEventListener('click', () => window.open(resUrl(r.photo_url), '_blank', 'noopener'));
    tdImg.appendChild(img);
    tr.appendChild(tdImg);

    const tdChip = document.createElement('td');
    const chip = document.createElement('span');
    chip.className = 'vision-chip ' + visionBadgeClass(r);
    chip.textContent = visionBadgeText(r);
    tdChip.appendChild(chip);
    tdChip.appendChild(document.createTextNode(' #' + r.photo_id));
    tr.appendChild(tdChip);

    const tdScene = document.createElement('td');
    tdScene.textContent = r.scene_label
      ? ({ indoor: '室内', outdoor: '室外' })[r.scene_label] + ' ' +
        Math.round((r.scene_score || 0) * 100) + '%'
      : '—';
    tr.appendChild(tdScene);

    const tdVer = document.createElement('td');
    tdVer.textContent = r.model_version || '—';
    tr.appendChild(tdVer);

    // 结论列用服务端返回的 feedback.text（前后端口径只此一份，页面不自己拼话术）；
    // action 也来自同一份 feedback，blocked/degraded 即使 decision=ok 也会提示重拍。
    const tdText = document.createElement('td');
    if (r.feedback && r.feedback.text) {
      tdText.textContent = r.feedback.text +
        (r.feedback.action ? ' · 建议：' + r.feedback.action : '');
      tdText.dataset.actionCode = r.feedback.action_code || '';
    } else {
      tdText.textContent = '—';
    }
    if (r.error) tdText.textContent = '推理失败：' + r.error;
    tr.appendChild(tdText);

    const tdHuman = document.createElement('td');
    if (r.human && r.human.verdict) {
      const v = ({ correct: '判对', wrong: '判错', unknown: '也判断不了' })[r.human.verdict] ||
        r.human.verdict;
      tdHuman.textContent = v + (r.human.corrected_label
        ? '（应为 ' + r.human.corrected_label + '）' : '');
      if (r.human.note) tdHuman.title = r.human.note;
    } else {
      tdHuman.textContent = '未复核';
    }
    tr.appendChild(tdHuman);

    // 询问列：这张照片有没有触发过主动询问、现在收口了没有（第 9 周）
    const tdAsk = document.createElement('td');
    if (r.inquiry) {
      const chip = document.createElement('span');
      chip.className = 'badge ' + askBadgeClass(r.inquiry);
      chip.textContent = r.inquiry.status_cn;
      chip.title = (r.inquiry.kind_cn || r.inquiry.kind) + ' · ' +
        (r.inquiry.note || '') + ' · 登记 ' + (r.inquiry.created_at_str || '—');
      tdAsk.appendChild(chip);
    } else {
      tdAsk.textContent = '未询问';
    }
    tr.appendChild(tdAsk);

    const tdAct = document.createElement('td');
    const box = document.createElement('div');
    box.className = 'vision-actions';
    const btnFix = document.createElement('button');
    btnFix.type = 'button';
    btnFix.textContent = '纠正';
    btnFix.addEventListener('click', () => openVisionFeedback(r));
    const btnShot = document.createElement('button');
    btnShot.type = 'button';
    btnShot.textContent = '重新采集';
    btnShot.title = '建一条 kind=camera 任务，板端拍完会自动重新推理';
    btnShot.addEventListener('click', () => visionRecapture(r.photo_id));
    box.appendChild(btnFix);
    box.appendChild(btnShot);
    tdAct.appendChild(box);
    tr.appendChild(tdAct);

    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  wrap.innerHTML = '';
  wrap.appendChild(table);
}

/** 重拍：复用采集任务的同一条链路（建任务 → 板端轮询领取 → 拍照上传 → 自动推理） */
async function visionRecapture(photoId) {
  if (!window.confirm('对照片 #' + photoId + ' 的判定结果发起重新采集？\n' +
                      '会新建一条拍照任务，板端拍完上传后会自动跑一次推理。')) return;
  try {
    const res = await apiPost('/api/v1/vision/recapture', { photo_id: photoId });
    const task = res && res.task;
    renderStatus('已下发重拍任务 ' + (task ? shortRid(task.request_id) : '') +
                 '（板端 ≤3 s 轮询领取）', 'info');
    if (task && task.request_id) watchTask(task.request_id);
    // 拍照要等板端，这里先刷一次让用户看到"任务已下发"，新结果由主轮询补上
    setTimeout(() => { refreshVision(); refreshGallery(); }, 4000);
  } catch (e) {
    renderStatus('⚠ 重拍任务下发失败：' + e.message, 'error');
  }
}

/** 打开人工纠正弹层 */
function openVisionFeedback(r) {
  visionState.pendingId = r.photo_id;
  const modal = el('visionModal');
  if (!modal) return;
  const sub = el('visionModalSub');
  if (sub) {
    sub.textContent = '#' + r.photo_id + ' · 模型判定「' + visionBadgeText(r) +
      '」· ' + (r.model_version || '—');
  }
  if (el('visionVerdict')) el('visionVerdict').value = r.human ? r.human.verdict : 'correct';
  if (el('visionCorrected')) el('visionCorrected').value = (r.human && r.human.corrected_label) || '';
  if (el('visionNote')) el('visionNote').value = (r.human && r.human.note) || '';
  modal.classList.remove('hidden');
}

function closeVisionFeedback() {
  const modal = el('visionModal');
  if (modal) modal.classList.add('hidden');
  visionState.pendingId = null;
}

/** 保存人工反馈：verdict=wrong 时后端强制要求 corrected_label（前端先挡一道，给更快的提示） */
async function saveVisionFeedback() {
  const pid = visionState.pendingId;
  if (!pid) return;
  const verdict = el('visionVerdict') ? el('visionVerdict').value : 'correct';
  const corrected = el('visionCorrected') ? el('visionCorrected').value : '';
  const note = el('visionNote') ? el('visionNote').value : '';
  if (verdict === 'wrong' && !corrected) {
    renderStatus('⚠ 判错时必须选一个正确答案（clear / blocked / degraded）', 'error');
    return;
  }
  try {
    await apiPost('/api/v1/vision/results/' + pid + '/feedback', {
      verdict: verdict,
      corrected_label: corrected || null,
      note: note || null,
    });
    renderStatus('已记录对照片 #' + pid + ' 的人工判断：' +
                 ({ correct: '判对', wrong: '判错', unknown: '也判断不了' })[verdict], 'info');
    closeVisionFeedback();
    await refreshVision();
    refreshGallery();          // 角标不随人工判断变化，但保持两处数据同源
  } catch (e) {
    renderStatus('⚠ 保存人工反馈失败：' + e.message, 'error');
  }
}

/* ------------------------------------------------------------------ *
 *  多源状态区分（第 10 周）
 *
 *  七个源各自一张五态卡片 + 一张板端观测流水表。数据来自 GET /api/v1/sources
 *  （下钻接口，不进 800 ms 主轮询的常驻请求；/devices 保持原样不动）。
 *  渲染一律 createElement + textContent：detail / note 是板端上报的自由文本，
 *  拼 innerHTML 等于把存储型 XSS 的入口开给任何能 POST 观测的客户端。
 * ------------------------------------------------------------------ */
const sourcesState = { device: '', data: null };

function renderSourceCounts(data) {
  const box = el('sourcesCounts');
  if (!box) return;
  box.innerHTML = '';
  if (!data) {
    box.textContent = '—（五态计数未知）';
    return;
  }
  const cn = data.state_cn || {};
  for (const k of SOURCE_STATE_ORDER) {
    const chip = document.createElement('span');
    chip.className = 'src-count';
    const b = document.createElement('b');
    b.textContent = String((data.states && data.states[k]) || 0);
    chip.appendChild(b);
    chip.appendChild(document.createTextNode(' 个' + (cn[k] || k)));
    box.appendChild(chip);
  }
}

function renderSources(data) {
  const grid = el('sourcesGrid');
  if (!grid) return;
  grid.innerHTML = '';
  const list = (data && data.sources) || [];
  if (!list.length) {
    const empty = document.createElement('div');
    empty.className = 'photo-empty';
    empty.textContent = '—（还没有多源状态：请先选择设备）';
    grid.appendChild(empty);
    return;
  }
  for (const s of list) {
    const card = document.createElement('div');
    card.className = 'src-card ' + s.state;
    card.dataset.source = s.source;      // 便于自动化断言按源定位
    card.dataset.state = s.state;

    const head = document.createElement('div');
    head.className = 'src-head';
    const name = document.createElement('span');
    name.className = 'src-name';
    name.textContent = s.name_cn || s.source;
    head.appendChild(name);
    const chip = document.createElement('span');
    chip.className = 'src-chip ' + s.state;
    chip.textContent = s.state_cn || s.state;
    head.appendChild(chip);
    const age = document.createElement('span');
    age.className = 'src-age';
    age.textContent = s.age_s == null ? '从未成功' : '数据年龄 ' + s.age_text;
    head.appendChild(age);
    card.appendChild(head);

    const note = document.createElement('p');
    note.className = 'src-note';
    note.textContent = s.note || '—';
    card.appendChild(note);

    const meta = document.createElement('p');
    meta.className = 'src-meta';
    let m = '证据 ' + s.evidence + ' · 成功 ' + s.ok_count + ' 次 · 失败 ' +
            s.fail_count + ' 次';
    if (s.no_fix_count) m += ' · 无解 ' + s.no_fix_count + ' 次';
    m += ' · 陈旧阈值 ' + s.stale_after_s + ' s';
    m += '\n最近成功 ' + (s.last_ok_at_str || '—') +
         ' · 最近失败 ' + (s.last_fail_at_str || '—');
    if (s.last_no_fix_at_str) m += ' · 最近无解 ' + s.last_no_fix_at_str;
    if (s.observation) {
      // outcome 才是「失败 / 无解」的分界；只看 ok 会把无解显示成「失败」。
      const oc = s.observation.outcome || (s.observation.ok ? 'ok' : 'fail');
      const ocCn = { ok: '正常', fail: '失败', no_fix: '无解' }[oc] || oc;
      const originCn = s.observation.origin === 'server_derived' ? '服务端派生' : '板端观测';
      m += '\n' + originCn + ' ' + (s.observation.received_at_str || '—') + '：' +
           (s.observation.detail || ocCn);
    }
    meta.textContent = m;
    card.appendChild(meta);
    grid.appendChild(card);
  }
}

function renderObsHistory(list) {
  const tb = el('obsHistoryBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（板端还没上报过观测：固件每 60 s 报一次 network / clock / imu）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const o of list) {
    const tr = document.createElement('tr');
    const detailTxt = (o.detail || '—') +
      (o.origin === 'server_derived' ? '（服务端派生）' : '');
    const texts = [
      o.received_at_str || '—',
      o.source_cn || o.source,
      null,                       // 第 3 列用 chip 渲染，见下
      detailTxt,
      o.ts_ms_str || '—',
      o.ts_ms == null ? '未带时刻' : (o.clock_synced ? '可信' : '未对时'),
    ];
    texts.forEach((txt, i) => {
      const td = document.createElement('td');
      if (i === 2) {
        // outcome 优先：no_fix 行的 ok 也是 0，只看 ok 会把「无解」误显示成「失败」。
        const oc = o.outcome || (o.ok ? 'ok' : 'fail');
        const chip = document.createElement('span');
        chip.className = 'src-chip ' +
          (oc === 'ok' ? 'ok' : oc === 'no_fix' ? 'no_fix' : 'failed');
        chip.textContent = { ok: '成功', fail: '失败', no_fix: '无解' }[oc] || oc;
        td.appendChild(chip);
      } else {
        td.textContent = txt;
      }
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

/** 拉一次多源状态 + 观测流水。两块各自 try/catch：流水挂了不该把卡片一起清空。 */
async function refreshSources() {
  const badge = el('sourcesBadge');
  const info = el('sourcesInfo');
  if (!state.current) {
    sourcesState.device = '';
    sourcesState.data = null;
    renderSourceCounts(null);
    renderSources(null);
    renderObsHistory([]);
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    if (info) info.textContent = '';
    refreshPositionAp();
    return;
  }
  let data;
  try {
    data = await apiGet('/api/v1/sources?device_id=' + encodeURIComponent(state.current));
  } catch (e) {
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    const grid = el('sourcesGrid');
    if (grid) {
      grid.innerHTML = '';
      const box = document.createElement('div');
      box.className = 'photo-empty';
      box.textContent = '—（多源状态查询失败：' + e.message + '）';
      grid.appendChild(box);
    }
    return;
  }
  sourcesState.device = state.current;
  sourcesState.data = data;
  renderSourceCounts(data);
  renderSources(data);
  const st = data.states || {};
  if (badge) {
    badge.className = 'badge ' + (st.failed ? 'err' : st.stale ? 'warn' : st.ok ? 'ok' : 'off');
    badge.textContent = st.failed ? st.failed + ' 个源失败'
      : st.stale ? st.stale + ' 个源陈旧'
      : st.ok ? st.ok + ' 个源在更新' : '全部未尝试';
  }
  if (info) info.textContent = '· 生成于 ' + (data.generated_at_str || '—');

  let obs = [];
  try {
    const o = await apiGet('/api/v1/observations?device_id=' +
                           encodeURIComponent(state.current) +
                           '&limit=' + OBS_HISTORY_LIMIT);
    obs = (o && o.observations) || [];
  } catch (e) {
    obs = [];
  }
  renderObsHistory(obs);
  refreshPositionAp();
}

/* ------------------------------------------------------------------ *
 *  位置源 P1：AP 位置登记（BSSID → 区域名）
 *
 *  BSSID 来自 network 观测；这里只维护「AP 在哪」的人工登记表。
 *  未登记的 AP → 位置源判 no_fix（橙，不是设备故障）；登记/注销后
 *  服务端会立刻给仍连在该 AP 的设备重算，所以这里刷新一次七源卡片。
 *  渲染一律 createElement + textContent：label/note 是人工输入，
 *  拼 innerHTML 等于开一个存储型 XSS 入口。
 * ------------------------------------------------------------------ */
const positionApState = { device: '', data: null, lastCurrent: null };

function renderPositionAp(data) {
  const badge = el('positionBadge');
  const info = el('positionInfo');
  const curBox = el('positionCurrent');
  const tb = el('apLocationsBody');
  if (!curBox || !tb) return;
  const locs = (data && data.ap_locations) || [];
  const cur = (data && data.current) || null;
  const posState = (data && data.position_state) || null;
  positionApState.lastCurrent = cur;

  if (badge) {
    const st = posState && posState.state;
    badge.className = 'badge ' + (st === 'ok' ? 'ok' : st === 'failed' ? 'err'
      : (st === 'stale' || st === 'no_fix') ? 'warn' : 'off');
    badge.textContent = st ? '位置源：' + (posState.state_cn || st) : '未选择设备';
  }
  if (info) {
    info.textContent = (data && data.generated_at_str)
      ? '· 生成于 ' + data.generated_at_str : '';
  }

  curBox.innerHTML = '';
  const lines = [];
  if (cur) {
    const reg = cur.registered
      ? '已登记：' + (cur.label || '—')
      : '未登记（位置源判「无解」，不是设备故障）';
    const rssi = cur.rssi_dbm == null ? '' : '（RSSI ' + cur.rssi_dbm + ' dBm）';
    lines.push('当前 AP：' + cur.bssid + rssi + ' · ' + reg +
               ' · 最近网络观测 ' + (cur.received_at_str || '—') +
               '（' + cur.age_s + ' s 前）');
  } else {
    lines.push('当前 AP：' + ((data && data.current_hint) || '未知'));
  }
  if (posState && posState.note) lines.push('位置源：' + posState.note);
  for (const line of lines) {
    const p = document.createElement('div');
    p.textContent = line;
    curBox.appendChild(p);
  }

  tb.innerHTML = '';
  if (!locs.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（还没有登记任何 AP：未登记的 AP 会让设备的位置源停在「无解」）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const loc of locs) {
    const tr = document.createElement('tr');
    const cells = [loc.bssid, loc.label || '—', loc.note || '—',
                   loc.updated_at_str || '—', loc.updated_by || '—'];
    for (const txt of cells) {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    }
    const tdBtn = document.createElement('td');
    const del = document.createElement('button');
    del.type = 'button';
    del.textContent = '注销';
    del.dataset.bssid = loc.bssid;
    del.addEventListener('click', () => deleteApLocation(loc.bssid));
    tdBtn.appendChild(del);
    tr.appendChild(tdBtn);
    tb.appendChild(tr);
  }
}

async function refreshPositionAp() {
  const badge = el('positionBadge');
  const curBox = el('positionCurrent');
  const did = state.current || '';
  const qs = did ? '?device_id=' + encodeURIComponent(did) : '';
  let data;
  try {
    data = await apiGet('/api/v1/position/ap-locations' + qs);
  } catch (e) {
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    if (curBox) curBox.textContent = '—（AP 登记表读取失败：' + e.message + '）';
    return;
  }
  positionApState.device = did;
  positionApState.data = data;
  renderPositionAp(data);
}

async function submitPositionAp() {
  const msg = el('apFormMsg');
  const bssidIn = el('apBssid');
  const labelIn = el('apLabel');
  const noteIn = el('apNote');
  const bssid = ((bssidIn && bssidIn.value) || '').trim();
  const label = ((labelIn && labelIn.value) || '').trim();
  const note = ((noteIn && noteIn.value) || '').trim();
  if (!bssid) { if (msg) msg.textContent = '请先填 BSSID（或点「填入当前 AP」）'; return; }
  if (!label) { if (msg) msg.textContent = '请填区域名，例如「3F-A 区」'; return; }
  if (msg) msg.textContent = '正在提交…';
  try {
    const res = await apiPost('/api/v1/position/ap-locations',
                              { bssid, label, note });
    const loc = (res && res.ap_location) || {};
    if (msg) msg.textContent = '已登记 ' + (loc.bssid || bssid) + ' → ' + (loc.label || label);
    if (bssidIn) bssidIn.value = '';
    if (labelIn) labelIn.value = '';
    if (noteIn) noteIn.value = '';
    await refreshPositionAp();
    refreshSources();
  } catch (e) {
    if (msg) msg.textContent = '登记失败：' + e.message;
  }
}

async function deletePositionAp(bssid) {
  const msg = el('apFormMsg');
  if (msg) msg.textContent = '正在注销 ' + bssid + '…';
  try {
    await apiDelete('/api/v1/position/ap-locations/' + encodeURIComponent(bssid));
    if (msg) msg.textContent = '已注销 ' + bssid + '（仍在线的设备位置源会变为「无解」）';
    await refreshPositionAp();
    refreshSources();
  } catch (e) {
    if (msg) msg.textContent = '注销失败：' + e.message;
  }
}

(function bindPositionApUi() {
  const btn = el('apRegisterBtn');
  if (btn) btn.addEventListener('click', () => { void submitPositionAp(); });
  const fill = el('apFillCurrent');
  if (fill) {
    fill.addEventListener('click', () => {
      const cur = positionApState.lastCurrent;
      const msg = el('apFormMsg');
      if (!cur || !cur.bssid) {
        if (msg) msg.textContent = '还没有可填入的当前 AP（板端需烧录带 bssid 的固件并联网）';
        return;
      }
      const bssidIn = el('apBssid');
      if (bssidIn) bssidIn.value = cur.bssid;
      if (msg) msg.textContent = cur.registered
        ? '已填入当前 AP（已登记为「' + (cur.label || '—') + '」，可改名后更新）'
        : '已填入当前 AP（尚未登记）';
    });
  }
})();

/* ------------------------------------------------------------------ *
 *  交互上下文（第 11 周）
 *
 *  三层对照（原始观测 / 派生状态 / 交互决策）+ 已知事实 + 待确认追问 +
 *  证据冲突 + 豁免。数据来自 GET /api/v1/context（按需下钻，不进 800 ms
 *  主轮询的常驻请求）与 GET /api/v1/context/conflicts（冲突样例留档）。
 *  渲染一律 createElement + textContent：detail / note / question 里混着
 *  板端上报的自由文本，拼 innerHTML 等于开一个存储型 XSS 入口。
 * ------------------------------------------------------------------ */
const contextState = { device: '', data: null };

/** 一条列表项。kind 决定左边框颜色；data-item-id / data-rule 便于自动化定位。 */
function ctxItem(o) {
  const box = document.createElement('div');
  box.className = 'ctx-item ' + (o.kind || '');
  if (o.itemId) box.dataset.itemId = o.itemId;
  if (o.rule) box.dataset.rule = o.rule;

  const head = document.createElement('div');
  head.className = 'ctx-head';
  const title = document.createElement('span');
  title.className = 'src-name';
  title.textContent = o.title;
  head.appendChild(title);
  if (o.chip) {
    const chip = document.createElement('span');
    chip.className = 'src-chip ' + (o.chipCls || 'never');
    chip.textContent = o.chip;
    head.appendChild(chip);
  }
  box.appendChild(head);

  const text = document.createElement('p');
  text.className = 'ctx-text';
  text.textContent = o.text || '—';
  box.appendChild(text);

  if (o.meta) {
    const meta = document.createElement('p');
    meta.className = 'ctx-meta';
    meta.textContent = o.meta;
    box.appendChild(meta);
  }
  if (o.refs && o.refs.length) {
    const refs = document.createElement('p');
    refs.className = 'ctx-refs';
    refs.textContent = '证据：' + o.refs.join(' · ');
    box.appendChild(refs);
  }
  return box;
}

function fillCtxList(boxId, items, emptyText) {
  const box = el(boxId);
  if (!box) return;
  box.innerHTML = '';
  if (!items.length) {
    const empty = document.createElement('div');
    empty.className = 'photo-empty';
    empty.textContent = emptyText;
    box.appendChild(empty);
    return;
  }
  items.forEach((it) => box.appendChild(it));
}

function renderCtxRules(data) {
  const box = el('ctxRules');
  const ver = el('ctxRuleVer');
  if (ver) ver.textContent = (data && data.rule_version) || '—';
  if (!box) return;
  box.innerHTML = '';
  const rules = (data && data.rules) || {};
  Object.keys(rules).sort().forEach((rid) => {
    const chip = document.createElement('span');
    chip.className = 'src-count';
    chip.dataset.rule = rid;
    const b = document.createElement('b');
    b.textContent = rid;
    chip.appendChild(b);
    chip.appendChild(document.createTextNode(' ' + rules[rid]));
    box.appendChild(chip);
  });
}

/** 三层对照表：一行一个源，横着看「原始证据 → 派生状态 → 交互决策」。 */
function renderCtxLayers(data) {
  const tb = el('ctxLayerBody');
  if (!tb) return;
  tb.innerHTML = '';
  const derived = (data && data.derived) || [];
  if (!derived.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（还没有上下文：请先选择设备）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  const decisions = (data && data.decisions) || [];
  for (const d of derived) {
    const tr = document.createElement('tr');
    tr.dataset.source = d.source;
    tr.dataset.state = d.state;

    const name = document.createElement('td');
    name.textContent = d.name_cn || d.source;
    tr.appendChild(name);

    const raw = document.createElement('td');
    raw.className = 'ctx-refs';
    raw.textContent = d.evidence_refs.length
      ? d.evidence_refs.length + ' 条：' + d.evidence_refs.join(' · ')
      : '—（没有任何原始证据）';
    tr.appendChild(raw);

    const st = document.createElement('td');
    const chip = document.createElement('span');
    chip.className = 'src-chip ' + d.state;
    chip.textContent = d.state_cn || d.state;
    st.appendChild(chip);
    st.appendChild(document.createTextNode(
      ' ' + (d.age_s == null ? '从未成功' : d.age_text)));
    tr.appendChild(st);

    const dec = document.createElement('td');
    const mine = decisions.filter((x) => x.source === d.source);
    dec.textContent = mine.length
      ? mine.map((x) => x.kind_cn + '·' + x.status_cn).join('；')
      : '—（无待办）';
    tr.appendChild(dec);

    const win = document.createElement('td');
    win.textContent = d.window_s + ' s · ' +
                      (d.within_window ? '窗口内' : '窗口外');
    tr.appendChild(win);

    const rule = document.createElement('td');
    rule.textContent = d.rule_id;
    tr.appendChild(rule);
    tb.appendChild(tr);
  }
}

function renderCtxFacts(list) {
  const items = list.map((f) => ctxItem({
    itemId: f.fact_id,
    rule: f.rule_id,
    title: f.fact_id,
    chip: f.rule_id,
    chipCls: f.within_window ? 'ok' : 'stale',
    text: f.text,
    meta: '更新于 ' + (f.updated_at_str || '—') + ' · 年龄 ' + f.age_text +
          ' · 窗口 ' + f.window_s + ' s（' +
          (f.within_window ? '窗口内' : '窗口外') + '） · ' + f.rule_version,
    refs: f.evidence_refs,
  }));
  fillCtxList('ctxFacts', items, '—（还没有已知事实：该设备没有任何证据）');
  const c = el('ctxFactsCount');
  if (c) c.textContent = '· ' + list.length + ' 条';
}

function renderCtxPending(list) {
  const items = list.map((p) => {
    let meta = '为什么问：' + p.why + '\n可选回答：' + p.options.join(' / ');
    if (p.answer_hint) meta += '\n' + p.answer_hint;
    const box = ctxItem({
      kind: 'pending',
      itemId: p.pending_id,
      rule: p.rule_id,
      title: p.pending_id,
      chip: p.rule_id,
      chipCls: 'never',
      text: p.question,
      meta: meta,
      refs: p.evidence_refs,
    });
    if (p.answerable && Array.isArray(p.options) && p.options.length) {
      const acts = document.createElement('div');
      acts.className = 'ctx-actions';
      p.options.forEach((opt, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ctx-answer-btn';
        btn.dataset.pendingId = p.pending_id;
        btn.dataset.answerIndex = String(idx);
        btn.textContent = opt;
        btn.addEventListener('click', () => {
          void answerCtxPending(p.pending_id, opt);
        });
        acts.appendChild(btn);
      });
      box.appendChild(acts);
    }
    return box;
  });
  fillCtxList('ctxPending', items,
              '—（暂无待确认：所有源都有窗口内的证据，也没有互相矛盾的证据）');
  const c = el('ctxPendingCount');
  if (c) c.textContent = '· ' + list.length + ' 条';
}

/** 回答待确认项：只写一条短期澄清事实（R10），再拉一次上下文刷新展示。 */
async function answerCtxPending(pendingId, answer) {
  const reply = el('ctxReply');
  try {
    await apiPost('/api/v1/context/pending/answer', {
      device_id: state.current,
      pending_id: pendingId,
      answer: answer,
      by: 'web',
    });
  } catch (e) {
    if (reply) reply.textContent = '—（记录回答失败：' + e.message + '）';
    return;
  }
  await refreshContext();
}

function renderCtxClarified(list) {
  const items = list.map((c) => ctxItem({
    kind: 'clarified',
    itemId: c.pending_id,
    rule: c.rule_id,
    title: c.pending_id,
    chip: '已回答',
    chipCls: 'ok',
    text: '回答：' + c.answer,
    meta: '原问题：' + c.question + '\n回答时间 ' + (c.answered_at_str || '—') +
          ' · 有效期至 ' + (c.answer_expires_at_str || '—') +
          '（TTL ' + c.answer_ttl_s + ' s，过期后重新列为待确认） · ' +
          c.rule_version,
    refs: c.evidence_refs,
  }));
  fillCtxList('ctxClarified', items,
              '—（还没有澄清记录：回答待确认项后短期保留）');
  const cnt = el('ctxClarifiedCount');
  if (cnt) cnt.textContent = '· ' + list.length + ' 条';
}

function renderCtxConflicts(list) {
  const items = list.map((x) => ctxItem({
    kind: 'conflict',
    itemId: x.rule_id,
    rule: x.rule_id,
    title: x.rule_id + ' ' + x.kind,
    chip: '需判断',
    chipCls: 'failed',
    text: x.detail,
    meta: '当前判据：' + x.resolution + ' · 涉及 ' + x.sources.join(' / '),
    refs: x.evidence_refs,
  }));
  fillCtxList('ctxConflicts', items, '—（没有发现互相矛盾的证据）');
  const c = el('ctxConflictsCount');
  if (c) c.textContent = '· ' + list.length + ' 条';
}

function renderCtxExplained(list) {
  const items = list.map((x) => ctxItem({
    kind: 'explained',
    itemId: x.rule_id + '#' + x.source,
    rule: x.rule_id,
    title: x.rule_id + ' 豁免',
    chip: '不是故障',
    chipCls: 'stale',
    text: x.detail,
    meta: x.resolution,
    refs: x.evidence_refs,
  }));
  fillCtxList('ctxExplained', items,
              '—（没有需要豁免的情况：陈旧都不是主动暂停造成的）');
  const c = el('ctxExplainedCount');
  if (c) c.textContent = '· ' + list.length + ' 条';
}

function renderCtxRaw(list) {
  const tb = el('ctxRawBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 8;
    td.textContent = '—（该设备还没有任何原始观测）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const r of list) {
    const tr = document.createElement('tr');
    tr.dataset.evidenceId = r.evidence_id;
    tr.dataset.source = r.source;
    if (r.evidence_type) tr.dataset.evidenceType = r.evidence_type;
    const basis = r.time_basis === 'device' ? '按原观测时间' : '按服务端接收时刻';
    const texts = [
      r.evidence_id,
      r.source,
      r.evidence_type_cn || '观测',
      null,                       // 第 4 列用 chip
      r.text,
      r.received_at_str || '—',
      r.age_text + ' / ' + r.window_s + ' s ' +
        (r.within_window ? '窗口内' : '窗口外') + '（' + basis + '）',
      r.device_ts_ms == null ? '未带时刻'
        : (r.device_ts_usable ? r.device_ts_str + '（可信）' : '未对时，不可用'),
    ];
    texts.forEach((txt, i) => {
      const td = document.createElement('td');
      if (i === 3) {
        const chip = document.createElement('span');
        if (r.is_model_inference) {
          chip.className = 'src-chip ' + (r.ok ? 'stale' : 'failed');
          chip.textContent = r.ok ? '模型推断' : '推断失败';
        } else {
          chip.className = 'src-chip ' + (r.ok ? 'ok' : 'failed');
          chip.textContent = r.ok ? '成功' : '失败';
        }
        td.appendChild(chip);
      } else {
        td.textContent = txt;
      }
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

function renderCtxConflictHistory(list) {
  const tb = el('ctxConflictHistoryBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 7;
    td.textContent = '—（还没有冲突样例：读取上下文时命中规则才会留档）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const x of list) {
    const tr = document.createElement('tr');
    tr.dataset.rule = x.rule_id;
    [
      x.detected_at_str || '—',
      x.rule_id,
      x.rule_version,
      x.kind,
      x.detail,
      x.resolution || '—',
      (x.evidence_refs || []).join(' · ') || '—',
    ].forEach((txt) => {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

/** 拉一次上下文 + 冲突留档。两块各自 try/catch：留档挂了不该把三层对照一起清空。 */
async function refreshContext() {
  const badge = el('contextBadge');
  const info = el('contextInfo');
  const reply = el('ctxReply');
  if (!state.current) {
    contextState.device = '';
    contextState.data = null;
    renderCtxRules(null);
    renderCtxLayers(null);
    renderCtxFacts([]);
    renderCtxPending([]);
    renderCtxClarified([]);
    renderCtxConflicts([]);
    renderCtxExplained([]);
    renderCtxRaw([]);
    renderCtxConflictHistory([]);
    if (reply) reply.textContent = '—（请先选择设备）';
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    if (info) info.textContent = '';
    return;
  }
  let data;
  try {
    data = await apiGet('/api/v1/context?device_id=' + encodeURIComponent(state.current));
  } catch (e) {
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    if (reply) reply.textContent = '—（交互上下文查询失败：' + e.message + '）';
    return;
  }
  contextState.device = state.current;
  contextState.data = data;
  renderCtxRules(data);
  renderCtxLayers(data);
  renderCtxFacts(data.known_facts || []);
  renderCtxPending(data.pending || []);
  renderCtxClarified(data.clarified || []);
  renderCtxConflicts(data.conflicts || []);
  renderCtxExplained(data.explained || []);
  renderCtxRaw(data.raw || []);
  if (reply) reply.textContent = data.reply || '—';

  const nc = (data.conflicts || []).length;
  const np = (data.pending || []).length;
  if (badge) {
    badge.className = 'badge ' + (nc ? 'err' : np ? 'warn' : 'ok');
    badge.textContent = nc ? nc + ' 条证据冲突'
      : np ? np + ' 条待确认' : '无需追问';
  }
  if (info) {
    info.textContent = '· 规则 ' + (data.rule_version || '—') +
                       ' · 生成于 ' + (data.generated_at_str || '—');
  }

  let hist = [];
  try {
    const h = await apiGet('/api/v1/context/conflicts?device_id=' +
                           encodeURIComponent(state.current) +
                           '&limit=' + CTX_CONFLICT_LIMIT);
    hist = (h && h.conflicts) || [];
  } catch (e) {
    hist = [];
  }
  renderCtxConflictHistory(hist);
}

/* ------------------------------------------------------------------ *
 *  主动提醒与用户纠错（第 12 周）
 *
 *  提醒就是一条 kind=vision_* 的事件。这一页补的是「用户说完之后，下一次
 *  真的不一样」：显式偏好（可改、可查、可回退）+ 五种有限反馈 + 配置逐版留档
 *  + 前后等长窗口对照。数据来自 /api/v1/reminders/{prefs,versions,feedback,
 *  compare} 与 /api/v1/events?active=1，都是下钻接口，不进 800 ms 常驻请求。
 *  渲染一律 createElement + textContent：note / detail / reason 里混着板端与
 *  用户输入的自由文本，拼 innerHTML 等于开一个存储型 XSS 入口。
 * ------------------------------------------------------------------ */
const remindersState = { device: '', prefs: null };

/** 配置差异里的值：布尔说开关，抑制窗说时刻，其余原样。 */
function rmDiffValue(field, v) {
  if (v === null || v === undefined) return '无';
  if (typeof v === 'boolean') return v ? '开' : '关';
  if (field === 'snooze_until' || field.startsWith('quiet_until.')) {
    return v ? fmtTsMs(v * 1000) : '无';
  }
  return String(v);
}

function rmDeltaText(n) {
  if (n === null || n === undefined) return '—';
  return (n > 0 ? '+' : '') + n;
}

/** 偏好视图 + 五道闸门此刻的状态。syncForm 为真才回填输入框，见 refreshReminders。 */
function renderRmPrefs(data, syncForm) {
  const ver = el('rmVersion');
  const box = el('rmSuppress');
  const meta = el('rmPrefsMeta');
  const cfg = (data && data.config) || null;
  if (ver) ver.textContent = data ? String(data.version) : '0';
  if (box) {
    box.innerHTML = '';
    if (!cfg) {
      box.textContent = '—（偏好未知）';
    } else {
      const chips = [
        ['开关', cfg.enabled ? '开' : '关'],
        ['冷却', cfg.cooldown_s + ' s'],
        ['有效期', cfg.ttl_s + ' s'],
        ['稍后', cfg.snoozed ? '静默中，剩 ' + cfg.snooze_left_text : '无'],
        ['纠正抑制', cfg.quiet_active.length
          ? cfg.quiet_active.join(' / ') : '无'],
      ];
      for (const [k, v] of chips) {
        const chip = document.createElement('span');
        chip.className = 'src-count';
        chip.dataset.pref = k;
        const b = document.createElement('b');
        b.textContent = k;
        chip.appendChild(b);
        chip.appendChild(document.createTextNode(' ' + v));
        box.appendChild(chip);
      }
    }
  }
  if (meta) {
    if (!data) {
      meta.textContent = '—';
    } else if (data.is_default) {
      const d = data.defaults || {};
      meta.textContent = '默认口径（还没改过）：冷却 ' + d.cooldown_s + ' s · 有效期 ' +
                         d.ttl_s + ' s · 开关 ' + (d.enabled ? '开' : '关') +
                         '。改一次就会留下第 1 版。';
    } else {
      meta.textContent = '第 ' + data.version + ' 版 · 来源 ' + (data.updated_by || '—') +
                         ' · 更新于 ' + (data.updated_at_str || '—') +
                         ' · 原因：' + (data.reason || '—') +
                         ' · 共 ' + data.versions + ' 个版本';
    }
  }
  if (syncForm && cfg) {
    if (el('rmEnabled')) el('rmEnabled').checked = !!cfg.enabled;
    if (el('rmCooldown')) el('rmCooldown').value = String(cfg.cooldown_s);
    if (el('rmTtl')) el('rmTtl').value = String(cfg.ttl_s);
  }
}

/** 待回应的提醒：每条挂四个动作按钮，「纠正」额外带一个标签下拉。 */
function renderRmQueue(list) {
  const items = list.map((ev) => {
    const box = ctxItem({
      kind: 'pending',
      itemId: ev.request_id,
      title: ev.kind_cn + ' · ' + shortRid(ev.request_id),
      chip: ev.status_cn,
      chipCls: ev.status === 'pending' ? 'never' : 'stale',
      text: ev.note || '—',
      meta: '登记于 ' + (ev.created_at_str || '—') + ' · 剩余有效期 ' +
            Math.max(0, Math.round(ev.ttl_left_s)) + ' s' +
            (ev.photo_id ? ' · 照片 #' + ev.photo_id : ''),
    });
    const acts = document.createElement('div');
    acts.className = 'rm-actions';
    for (const a of RM_QUEUE_ACTIONS) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = RM_BTN_CN[a];
      btn.dataset.action = a;
      btn.dataset.requestId = ev.request_id;
      btn.addEventListener('click', () => sendReminderFeedback(ev, a, acts));
      acts.appendChild(btn);
      if (a === 'correct') {
        const sel = document.createElement('select');
        sel.dataset.role = 'corrected';
        sel.title = '纠正必须说清楚「实际是什么」，否则抑制窗没有依据';
        for (const key of Object.keys(RM_LABEL_CN)) {
          const op = document.createElement('option');
          op.value = key;
          op.textContent = RM_LABEL_CN[key];
          sel.appendChild(op);
        }
        acts.appendChild(sel);
      }
    }
    box.appendChild(acts);
    return box;
  });
  fillCtxList('rmQueue', items,
              '—（没有待回应的提醒：问题已收口，或新询问被五道闸门挡下了）');
  const c = el('rmQueueCount');
  if (c) c.textContent = '· ' + list.length + ' 条';
}

function renderRmVersions(list, currentVersion) {
  const tb = el('rmVersionsBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（还没有配置变更：改一次偏好或给一次反馈就会留下第 1 版）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const v of list) {
    const tr = document.createElement('tr');
    tr.dataset.version = String(v.version);
    const isCurrent = v.version === currentVersion;

    const num = document.createElement('td');
    num.textContent = 'v' + v.version + (isCurrent ? '（当前）' : '');
    tr.appendChild(num);

    for (const txt of [v.changed_at_str || '—',
                       v.action_cn + ' · ' + (v.changed_by || '—'),
                       v.reason || '—']) {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    }

    const diff = document.createElement('td');
    const lines = (v.diff || []).map((d) =>
      d.field + '：' + rmDiffValue(d.field, d.before) + ' → ' +
      rmDiffValue(d.field, d.after));
    const pre = document.createElement('div');
    pre.className = 'rm-diff';
    pre.textContent = lines.length ? lines.join('\n') : '—（与上一版内容相同）';
    diff.appendChild(pre);
    tr.appendChild(diff);

    const act = document.createElement('td');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = '回退到此版';
    btn.dataset.rollback = String(v.version);
    btn.disabled = isCurrent;
    btn.addEventListener('click', () => rollbackReminderPrefs(v.version));
    act.appendChild(btn);
    tr.appendChild(act);
    tb.appendChild(tr);
  }
}

function renderRmFeedback(list) {
  const tb = el('rmFeedbackBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 5;
    td.textContent = '—（还没有用户反馈）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const f of list) {
    const tr = document.createElement('tr');
    tr.dataset.action = f.action;
    const c = f.correction || {};
    const extra = [];
    if (c.corrected_label) {
      extra.push('纠正为「' + (RM_LABEL_CN[c.corrected_label] || c.corrected_label) + '」');
    }
    if (c.snooze_s) extra.push('静默 ' + c.snooze_s + ' s');
    if (c.recapture_request_id) extra.push('重拍任务 ' + shortRid(c.recapture_request_id));
    if (c.vision_note) extra.push(c.vision_note);
    const texts = [
      f.created_at_str || '—',
      f.action_cn + ' · ' + (EVENT_BY_CN[f.by] || f.by || '—'),
      f.kind ? f.kind_cn : '—（不涉及具体提醒）',
      (f.detail || '—') + (extra.length ? '\n' + extra.join(' · ') : ''),
      f.version_before === f.version_after
        ? 'v' + f.version_after + '（未变）'
        : 'v' + f.version_before + ' → v' + f.version_after,
    ];
    texts.forEach((txt) => {
      const td = document.createElement('td');
      td.className = 'rm-diff';
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

/** 前后对照：两张表共用一个 window_s，不等长的对照会把「时间更久」说成「效果更好」。 */
function renderRmCompare(cmp) {
  const reply = el('rmCompareReply');
  const info = el('rmCompareInfo');
  const tb = el('rmCompareBody');
  const sb = el('rmSourceBody');
  if (reply) {
    reply.textContent = cmp ? cmp.reply
      : '—（还没有配置变更，改一次偏好或给一次反馈就能对照）';
  }
  if (info) {
    info.textContent = cmp
      ? '· 第 ' + cmp.split_version + ' 版（' + (cmp.split_at_str || '—') +
        '）· 前后各 ' + cmp.window_s + ' s'
      : '';
  }
  if (tb) {
    tb.innerHTML = '';
    if (!cmp) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 4;
      td.textContent = '—';
      tr.appendChild(td);
      tb.appendChild(tr);
    } else {
      const b = cmp.before, a = cmp.after, d = cmp.delta;
      const rows = [
        ['提醒条数', b.reminders, a.reminders, d.reminders],
        ['其中重复提醒（同类型第二次起）', b.repeat_reminders, a.repeat_reminders,
         d.repeat_reminders],
        ['无人处理而超时', b.unanswered, a.unanswered, d.unanswered],
        ['用户反馈次数', b.feedback_total, a.feedback_total, d.feedback_total],
        ['确认后的重拍任务', b.recapture_tasks.total, a.recapture_tasks.total,
         d.recapture_total],
        ['其中已完成', b.recapture_tasks.by_status.completed || 0,
         a.recapture_tasks.by_status.completed || 0, d.recapture_completed],
        ['证据冲突留档', b.conflicts, a.conflicts, d.conflicts],
      ];
      for (const [label, bv, av, dv] of rows) {
        const tr = document.createElement('tr');
        tr.dataset.metric = label;
        [label, String(bv), String(av), rmDeltaText(dv)].forEach((txt) => {
          const td = document.createElement('td');
          td.textContent = txt;
          tr.appendChild(td);
        });
        tb.appendChild(tr);
      }
    }
  }
  if (sb) {
    sb.innerHTML = '';
    const list = (cmp && cmp.by_source) || [];
    if (!list.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 5;
      td.textContent = '—';
      tr.appendChild(td);
      sb.appendChild(tr);
    } else {
      for (const s of list) {
        const tr = document.createElement('tr');
        tr.dataset.source = s.source;
        const na = (v) => (v === null || v === undefined ? '查不到' : String(v));
        [s.name_cn, na(s.before_evidence), na(s.after_evidence),
         rmDeltaText(s.delta),
         s.note || ('窗口内提醒 ' + s.before_reminders + ' → ' +
                    s.after_reminders + ' 条')].forEach((txt) => {
          const td = document.createElement('td');
          td.textContent = txt;
          tr.appendChild(td);
        });
        sb.appendChild(tr);
      }
    }
  }
}

/** 拉一次偏好 / 待回应 / 版本 / 反馈 / 对照。各块独立 try/catch，一块挂了不清空其余。
 *  opts.syncForm 只在「换设备」和「刚提交过」时为真：轮询回填会把用户正在输入的
 *  数字覆盖掉，所以节流刷新刻意不动表单。 */
async function refreshReminders(opts) {
  const badge = el('remindersBadge');
  const info = el('remindersInfo');
  if (!state.current) {
    remindersState.device = '';
    remindersState.prefs = null;
    renderRmPrefs(null, true);
    renderRmQueue([]);
    renderRmVersions([], 0);
    renderRmFeedback([]);
    renderRmCompare(null);
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    if (info) info.textContent = '';
    return;
  }
  const dev = encodeURIComponent(state.current);
  let prefs;
  try {
    prefs = await apiGet('/api/v1/reminders/prefs?device_id=' + dev);
  } catch (e) {
    if (badge) { badge.className = 'badge off'; badge.textContent = '不可用'; }
    if (info) info.textContent = '· 偏好查询失败：' + e.message;
    return;
  }
  const changedDevice = remindersState.device !== state.current;
  remindersState.device = state.current;
  remindersState.prefs = prefs;
  renderRmPrefs(prefs, !!(opts && opts.syncForm) || changedDevice);

  let queue = [];
  try {
    const evs = await apiGet('/api/v1/events?device_id=' + dev +
                             '&active=1&limit=' + RM_QUEUE_LIMIT);
    queue = ((evs && evs.events) || []).filter((x) => x.is_vision);
  } catch (e) {
    queue = [];
  }
  renderRmQueue(queue);

  const cfg = prefs.config;
  if (badge) {
    if (!cfg.enabled) {
      badge.className = 'badge off';
      badge.textContent = '已关闭主动提醒';
    } else if (cfg.snoozed) {
      badge.className = 'badge warn';
      badge.textContent = '稍后静默中';
    } else if (queue.length) {
      badge.className = 'badge warn';
      badge.textContent = queue.length + ' 条待回应';
    } else {
      badge.className = 'badge ok';
      badge.textContent = '提醒开启';
    }
  }
  if (info) {
    info.textContent = '· 第 ' + prefs.version + ' 版 · 闸门顺序：关闭 > 稍后 > ' +
                       '纠正抑制 > 同类型未收口 > 冷却';
  }

  let vers = null;
  try {
    vers = await apiGet('/api/v1/reminders/versions?device_id=' + dev +
                        '&limit=' + RM_VERSION_LIMIT);
  } catch (e) {
    vers = null;
  }
  renderRmVersions((vers && vers.versions) || [], prefs.version);

  let fb = null;
  try {
    fb = await apiGet('/api/v1/reminders/feedback?device_id=' + dev +
                      '&limit=' + RM_FEEDBACK_LIMIT);
  } catch (e) {
    fb = null;
  }
  renderRmFeedback((fb && fb.feedback) || []);

  // 没有任何版本时 /compare 返回 400，那是正常状态而不是故障，所以先看版本数
  if (vers && vers.total > 0) {
    try {
      renderRmCompare(await apiGet('/api/v1/reminders/compare?device_id=' + dev));
    } catch (e) {
      renderRmCompare(null);
    }
  } else {
    renderRmCompare(null);
  }
}

async function sendReminderFeedback(ev, action, acts) {
  if (!state.current) return;
  const body = { device_id: state.current, action: action,
                 request_id: ev.request_id, by: 'web' };
  if (action === 'correct') {
    const sel = acts.querySelector('select[data-role="corrected"]');
    body.corrected_label = sel ? sel.value : 'clear';
  }
  try {
    const res = await apiPost('/api/v1/reminders/feedback', body);
    let msg = '已记录「' + res.action_cn + '」：' + res.detail;
    if (res.recapture_task) msg += ' 重拍任务 ' + shortRid(res.recapture_task.request_id);
    if (res.recapture_error) msg += ' ⚠ 重拍任务下发失败：' + res.recapture_error;
    renderStatus(msg, res.recapture_error ? 'error' : 'info');
    if (res.recapture_task) watchTask(res.recapture_task.request_id);
    await refreshReminders({ syncForm: true });
  } catch (e) {
    renderStatus('⚠ 提交反馈失败：' + e.message, 'error');
  }
}

async function saveReminderPrefs() {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备', 'error');
    return;
  }
  const patch = {
    enabled: el('rmEnabled').checked,
    cooldown_s: Number(el('rmCooldown').value),
    ttl_s: Number(el('rmTtl').value),
  };
  try {
    const res = await apiPost('/api/v1/reminders/prefs', {
      device_id: state.current, patch: patch, reason: '网页显式修改偏好',
    });
    const n = (res.diff || []).length;
    renderStatus('偏好已保存：第 ' + res.version_before + ' → ' + res.version_after +
                 ' 版，改了 ' + n + ' 个字段' +
                 (n ? '' : '（内容与上一版相同，仍留一版便于追溯）'), 'info');
    await refreshReminders({ syncForm: true });
  } catch (e) {
    renderStatus('⚠ 保存偏好失败：' + e.message, 'error');
  }
}

/** 恢复默认走反馈动作而不是直接写 patch：这样「谁在什么时候要求回默认」也进反馈流水。 */
async function resetReminderPrefs() {
  if (!state.current) {
    renderStatus('⚠ 请先选择设备', 'error');
    return;
  }
  if (!window.confirm('把该设备的提醒偏好整体恢复默认？\n' +
                      '会清掉纠正抑制与稍后静默，冷却与有效期回环境变量口径。\n' +
                      '历史版本一行不删，仍可回退。')) return;
  try {
    const res = await apiPost('/api/v1/reminders/feedback', {
      device_id: state.current, action: 'reset_default', by: 'web',
    });
    renderStatus('已恢复默认：第 ' + res.version_before + ' → ' + res.version_after +
                 ' 版。' + res.detail, 'info');
    await refreshReminders({ syncForm: true });
  } catch (e) {
    renderStatus('⚠ 恢复默认失败：' + e.message, 'error');
  }
}

/** 回退 = 用旧配置写一个**新版本**，历史一行不删（同 git revert 的语义）。 */
async function rollbackReminderPrefs(version) {
  if (!state.current) return;
  if (!window.confirm('回退到第 ' + version + ' 版偏好？\n' +
                      '会用它的内容新写一版，现有历史全部保留。')) return;
  try {
    const res = await apiPost('/api/v1/reminders/rollback', {
      device_id: state.current, version: version,
    });
    renderStatus(res.code === 'DUPLICATE'
      ? '当前就是第 ' + version + ' 版，无需回退'
      : '已回退到第 ' + res.rolled_back_to + ' 版的内容，新版本号 v' +
        res.version_after, 'info');
    await refreshReminders({ syncForm: true });
  } catch (e) {
    renderStatus('⚠ 回退失败：' + e.message, 'error');
  }
}

/** /api/v1/latest 现在带回 trigger / request_id，回填到数据卡片 */
function renderTrace(latest) {
  const up = (latest && latest.upload) || {};
  if ($.vTrigger) {
    $.vTrigger.textContent = up.trigger
      ? (up.trigger === 'manual' ? 'manual（按需采集）' : 'periodic（周期上报）')
      : '—';
  }
  if ($.vRequestId) {
    $.vRequestId.textContent = up.request_id || '—（周期批次不带任务号）';
  }
}

$.captureBtn.addEventListener('click', () => captureOnce());
$.pauseBtn.addEventListener('click', () => pausePeriodic());
$.resumeBtn.addEventListener('click', () => resumePeriodic());
$.photoBtn.addEventListener('click', () => capturePhoto());
if ($.photoMore) {
  $.photoMore.addEventListener('click', () => {
    if (galleryShown >= PHOTO_MAX_SHOWN) return;
    galleryShown = Math.min(galleryShown + PHOTO_LIMIT, PHOTO_MAX_SHOWN);
    refreshGallery();
  });
}
$.previewBtn.addEventListener('click', () => togglePreview());
if ($.timerStartBtn) $.timerStartBtn.addEventListener('click', () => startPhotoTimer());
if ($.timerStopBtn) $.timerStopBtn.addEventListener('click', () => stopPhotoTimer());
if ($.captureTokenSave) {
  $.captureTokenSave.addEventListener('click', () => {
    saveCaptureToken(($.captureToken.value || '').trim());
    refreshCaptureAuth();
    renderStatus('已保存 operator Token（仅本次浏览器会话）', 'info');
  });
}
if ($.captureTokenClear) {
  $.captureTokenClear.addEventListener('click', () => {
    saveCaptureToken('');
    if ($.captureToken) $.captureToken.value = '';
    refreshCaptureAuth();
    renderStatus('已清除 operator Token', 'info');
  });
}

// 视觉结果：人工纠正弹层的保存/取消。弹层元素在 index.html 里是常驻 DOM，
// 所以这里可以一次性绑定；pendingId 为空的保存请求直接返回，不会打空接口。
if (el('visionFeedbackSave')) {
  el('visionFeedbackSave').addEventListener('click', () => saveVisionFeedback());
}
if (el('visionFeedbackCancel')) {
  el('visionFeedbackCancel').addEventListener('click', () => closeVisionFeedback());
}
if (el('visionModal')) {
  // 点遮罩关闭；点弹层内部不关（事件冒泡到 modal 才判定）
  el('visionModal').addEventListener('click', (ev) => {
    if (ev.target === el('visionModal')) closeVisionFeedback();
  });
}

// 提醒偏好：保存与恢复默认。两个按钮在 index.html 里是常驻 DOM，一次性绑定即可；
// 每条提醒的四个动作按钮和版本表的回退按钮随行重建，绑定在各自的渲染函数里。
if (el('rmSaveBtn')) {
  el('rmSaveBtn').addEventListener('click', () => saveReminderPrefs());
}
if (el('rmResetBtn')) {
  el('rmResetBtn').addEventListener('click', () => resetReminderPrefs());
}

// 切换设备后回填该设备最近的任务、任务历史与对照区（等待 poll() 完成设备切换）
$.deviceSel.addEventListener('change', () => {
  stopTaskWatch();
  HIST.offset = 0;                 // 历史记录回到第一页（换设备了）
  setTimeout(refreshSidePanels, 900);
  setTimeout(refreshHistory, 900);
});

// 设备列表首次加载后按钮才可用；这里先放开，点击时会校验是否已选设备
$.captureBtn.disabled = false;
$.pauseBtn.disabled = false;
$.resumeBtn.disabled = false;
$.photoBtn.disabled = false;
$.previewBtn.disabled = false;
syncFormFromUrl();       // 先让 ?samples=/&rate=/&timeout=/&source=/&pause= 覆盖表单初值
refreshSidePanels();

// 便于自动化验证：用 /ui/?autocapture=1 打开页面即触发一次采集（等价于点按钮），
// 无需人工点击也能核对「建任务 → 板端领取 → 带 request_id 回传」这条链路。
// 这几个自动参数同时会把分区切到对应那一页，否则动作发生在隐藏面板里，人看不到结果。
// （switchTab 用 setTimeout 推迟到脚本求值结束：TABS/activeTab 定义在文件末尾，
//   这行同步执行会命中 TDZ；initTabs 在求值阶段跑完，0 ms 回调随后覆盖它。）
try {
  const params = new URLSearchParams(window.location.search);
  if (params.get('autocapture') === '1') {
    setTimeout(() => switchTab('task'), 0);
    setTimeout(captureOnce, 1200);
  }
  // ?autophoto=1：打开页面即触发一次拍照（等价于点「拍一张照片」），
  // 用于自动核对「建 camera 任务 → 板端拍照上传 → 画廊出现新照片」这条链路。
  if (params.get('autophoto') === '1') {
    setTimeout(() => switchTab('camera'), 0);
    setTimeout(capturePhoto, 1200);
  }
  // ?autopause=1[&pause=90]：打开页面即触发一次「暂停周期」（等价于点按钮），
  // 用于自动核对「建 pause 任务 → 板端 applied → device_control 置停止中」这条链路。
  if (params.get('autopause') === '1') {
    setTimeout(() => switchTab('control'), 0);
    const dur = Number(params.get('pause') || TASK_LIMITS.pauseDefault);
    setTimeout(() => createTask('pause', { duration_s: dur }), 1200);
  }
  // ?autoresume=1：打开页面即触发一次「恢复周期」（提前结束暂停窗口）
  if (params.get('autoresume') === '1') {
    setTimeout(() => switchTab('control'), 0);
    setTimeout(() => createTask('resume'), 1200);
  }
  // ?autovoice=1&voice_text=查看系统状态：自动走一次文字版语音助手链路，
  // 用于无头浏览器验证输入 → Agent → 结果气泡/时序日志（不伪造麦克风录音）。
  if (params.get('autovoice') === '1') {
    setTimeout(() => switchTab('voice'), 0);
    setTimeout(() => {
      if (!$.voiceInput) return;
      $.voiceInput.value = params.get('voice_text') || '查看系统状态';
      voiceSubmit($.voiceInput.value, { inputSource: '自动验收文字输入' });
    }, 1200);
  }
} catch (e) {
  /* 不支持 URLSearchParams 的环境忽略即可 */
}

/* ------------------------------------------------------------------ *
 *  三维姿态视图：纯 Canvas 2D 手写正交投影（无第三方库 / 无 CDN）
 *
 *  屏幕约定：ax → 右，ay → 上，az → 朝向观察者；绕 Y 轴偏航、绕屏幕水平轴俯仰，
 *  正交投影（不做透视除法，读数稳定，CPU 开销小）。地面网格画在 y = -L 平面，
 *  当前向量在 XZ 平面上的投影用虚线落到网格上。
 * ------------------------------------------------------------------ */

const SCENE = {
  yaw: -0.65,       // 偏航角（弧度）
  pitch: 0.42,      // 俯仰角
  zoom: 1,
  auto: true,
  dragging: false,
  lastX: 0,
  lastY: 0,
};

const SCENE_AXIS_LEN = 12;        // 轴长（m/s²，覆盖 1 g ≈ 9.81）
const SCENE_G = 9.80665;          // 重力参考值
const SCENE_TRAJ_MAX = 600;       // 轨迹最多绘制点数（超出则抽样）
const SCENE_COLORS = {
  ax: '#cf222e', ay: '#1a7f37', az: '#2563eb',
  vector: '#111827', gravity: '#8b95a1', traj: 'rgba(37, 99, 235, .45)',
  grid: '#eef1f5', ground: '#c8ccd2',
};

/** 世界坐标 (x, y, z) → 屏幕坐标；depth 供将来做远近排序 */
function project3D(x, y, z, w, h, scale) {
  const cy = Math.cos(SCENE.yaw), sy = Math.sin(SCENE.yaw);
  const cp = Math.cos(SCENE.pitch), sp = Math.sin(SCENE.pitch);
  const x1 = x * cy - z * sy;      // 绕 Y 轴偏航
  const z1 = x * sy + z * cy;
  const y2 = y * cp - z1 * sp;     // 绕屏幕水平轴俯仰
  const z2 = y * sp + z1 * cp;
  const s = scale * SCENE.zoom;
  return { x: w / 2 + x1 * s, y: h / 2 - y2 * s, depth: z2 };
}

/** 带箭头的线段（箭头在屏幕空间计算，保证各视角下大小一致） */
function drawArrow(ctx, from, to, color, width, dashed) {
  const dx = to.x - from.x, dy = to.y - from.y;
  const len = Math.hypot(dx, dy);
  if (len < 2) return;
  const ux = dx / len, uy = dy / len;
  const head = Math.min(10, Math.max(5, len * 0.16));
  const bx = to.x - ux * head, by = to.y - uy * head;
  ctx.save();
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = width;
  if (dashed) ctx.setLineDash([5, 4]);
  ctx.beginPath();
  ctx.moveTo(from.x, from.y);
  ctx.lineTo(bx, by);
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.beginPath();
  ctx.moveTo(to.x, to.y);
  ctx.lineTo(bx - uy * head * 0.45, by + ux * head * 0.45);
  ctx.lineTo(bx + uy * head * 0.45, by - ux * head * 0.45);
  ctx.closePath();
  ctx.fill();
  ctx.restore();
}

/** 地面网格（y = -L 平面）+ 网格原点十字 */
function drawGround3D(ctx, w, h, scale, L) {
  const steps = 4;
  ctx.save();
  ctx.lineWidth = 1;
  for (let i = 0; i <= steps; i++) {
    const t = -L + (2 * L * i) / steps;
    ctx.strokeStyle = (i * 2 === steps) ? SCENE_COLORS.ground : SCENE_COLORS.grid;
    for (const seg of [[t, -L, t, L], [-L, t, L, t]]) {
      const a = project3D(seg[0], -L, seg[1], w, h, scale);
      const b = project3D(seg[2], -L, seg[3], w, h, scale);
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
    }
  }
  ctx.restore();
}

/** 三轴箭头 + 轴标签，返回屏幕原点 */
function drawAxes3D(ctx, w, h, scale, L) {
  const o = project3D(0, 0, 0, w, h, scale);
  const tips = {
    ax: project3D(L, 0, 0, w, h, scale),
    ay: project3D(0, L, 0, w, h, scale),
    az: project3D(0, 0, L, w, h, scale),
  };
  ctx.font = '12px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  for (const key of ['ax', 'ay', 'az']) {
    drawArrow(ctx, o, tips[key], SCENE_COLORS[key], 1.6, false);
    ctx.fillStyle = SCENE_COLORS[key];
    ctx.fillText(key, tips[key].x, tips[key].y);
  }
  ctx.fillStyle = '#6b7280';
  ctx.font = '11px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'bottom';
  ctx.fillText('轴长 ' + L + ' m/s²', 10, h - 8);
  return o;
}

/** 轨迹折线（抽样到 SCENE_TRAJ_MAX 点；起点灰、终点蓝） */
function drawTrajectory3D(ctx, w, h, scale, points) {
  if (!points || points.length < 2) return;
  const step = Math.max(1, Math.floor(points.length / SCENE_TRAJ_MAX));
  ctx.save();
  ctx.strokeStyle = SCENE_COLORS.traj;
  ctx.lineWidth = 1.2;
  ctx.beginPath();
  let started = false;
  for (let i = 0; i < points.length; i += step) {
    const p = points[i];
    if (!isFinite(p.ax) || !isFinite(p.ay) || !isFinite(p.az)) {
      started = false;
      continue;
    }
    const s = project3D(p.ax, p.ay, p.az, w, h, scale);
    if (!started) {
      ctx.moveTo(s.x, s.y);
      started = true;
    } else {
      ctx.lineTo(s.x, s.y);
    }
  }
  ctx.stroke();

  const first = points[0];
  const last = points[points.length - 1];
  const a = project3D(first.ax, first.ay, first.az, w, h, scale);
  const b = project3D(last.ax, last.ay, last.az, w, h, scale);
  ctx.fillStyle = '#9aa4b2';
  ctx.beginPath();
  ctx.arc(a.x, a.y, 2.5, 0, Math.PI * 2);
  ctx.fill();
  ctx.fillStyle = SCENE_COLORS.az;
  ctx.beginPath();
  ctx.arc(b.x, b.y, 3, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

function sceneEmptyText(ctx, w, h, text) {
  ctx.fillStyle = '#6b7280';
  ctx.font = '13px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, w / 2, h / 2);
}

/**
 * 主绘制：地面网格 + 三轴 + 轨迹 + 当前向量（含分量/投影虚线）+ 重力参考。
 * points: [{t, ax, ay, az}, …]，按 t 升序（即 /api/v1/window 的返回值）
 */
function drawScene3D(points) {
  const cv = $.scene3d;
  if (!cv || !cv.getContext) return;
  const ctx = cv.getContext('2d');
  const { w, h } = fitCanvas(cv, ctx);
  ctx.clearRect(0, 0, w, h);

  const L = SCENE_AXIS_LEN;
  const scale = Math.min(w, h) / (L * 3.6);     // 让 ±L 落在画布中部

  drawGround3D(ctx, w, h, scale, L);
  const o = drawAxes3D(ctx, w, h, scale, L);
  drawTrajectory3D(ctx, w, h, scale, points);

  const last = (points && points.length) ? points[points.length - 1] : null;
  if (!last || !isFinite(last.ax) || !isFinite(last.ay) || !isFinite(last.az)) {
    sceneEmptyText(ctx, w, h, '等待数据……（板端上传后此处实时刷新）');
    updateSceneInfo(null, points);
    return;
  }

  const v = project3D(last.ax, last.ay, last.az, w, h, scale);
  const comps = [
    [project3D(last.ax, 0, 0, w, h, scale), SCENE_COLORS.ax],
    [project3D(0, last.ay, 0, w, h, scale), SCENE_COLORS.ay],
    [project3D(0, 0, last.az, w, h, scale), SCENE_COLORS.az],
  ];
  const shadow = project3D(last.ax, -L, last.az, w, h, scale);

  ctx.save();                     // 分量 + 地面投影（虚线，画在下层）
  ctx.setLineDash([4, 4]);
  ctx.lineWidth = 1.2;
  for (const [tip, color] of comps) {
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(o.x, o.y);
    ctx.lineTo(tip.x, tip.y);
    ctx.stroke();
  }
  ctx.strokeStyle = SCENE_COLORS.ground;
  ctx.beginPath();
  ctx.moveTo(v.x, v.y);
  ctx.lineTo(shadow.x, shadow.y);
  ctx.stroke();
  ctx.restore();

  const gz = (last.az >= 0 ? 1 : -1) * SCENE_G;   // 重力参考：与 az 同向取 +g
  const g = project3D(0, 0, gz, w, h, scale);
  drawArrow(ctx, o, g, SCENE_COLORS.gravity, 1.4, true);
  ctx.fillStyle = '#6b7280';
  ctx.font = '11px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  ctx.fillText('g', g.x, g.y - 4);

  drawArrow(ctx, o, v, SCENE_COLORS.vector, 2.6, false);   // 当前向量（最上层）
  ctx.fillStyle = SCENE_COLORS.vector;
  ctx.beginPath();
  ctx.arc(v.x, v.y, 3.5, 0, Math.PI * 2);
  ctx.fill();

  drawSceneLegend(ctx, last);
  updateSceneInfo(last, points);
}

function drawSceneLegend(ctx, p) {
  const mag = Math.sqrt(p.ax * p.ax + p.ay * p.ay + p.az * p.az);
  const deg = (r) => (r * 180 / Math.PI).toFixed(0);
  const lines = [
    'a = (' + p.ax.toFixed(2) + ', ' + p.ay.toFixed(2) + ', ' + p.az.toFixed(2) + ') m/s²',
    '|a| = ' + mag.toFixed(2) + ' m/s²    g = ' + SCENE_G.toFixed(2),
    '偏航 ' + deg(SCENE.yaw) + '° · 俯仰 ' + deg(SCENE.pitch) +
      '° · 缩放 ' + SCENE.zoom.toFixed(2) + '×',
  ];
  ctx.save();
  ctx.font = '12px "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  ctx.fillStyle = '#1f2933';
  lines.forEach((t, i) => ctx.fillText(t, 10, 10 + i * 16));
  ctx.restore();
}

function updateSceneInfo(last, points) {
  if (!$.sceneInfo) return;
  if (!last) {
    $.sceneInfo.textContent = '暂无数据';
    return;
  }
  const mag = Math.sqrt(last.ax * last.ax + last.ay * last.ay + last.az * last.az);
  $.sceneInfo.textContent = '|a| = ' + mag.toFixed(2) + ' m/s² · 轨迹 ' +
                            ((points || []).length) + ' 点';
}

/* ---- 交互：拖拽旋转 / 滚轮缩放 / 双击或按钮复位 / 自动旋转 ---- */

function resetScene() {
  SCENE.yaw = -0.65;
  SCENE.pitch = 0.42;
  SCENE.zoom = 1;
  drawScene3D(state.lastPoints || []);
}

let sceneLastFrame = 0;

/** 自动旋转：rAF 驱动并限到约 30 fps，避免无谓重绘 */
function sceneRotateLoop(ts) {
  const now = (typeof ts === 'number') ? ts : performance.now();
  if (SCENE.auto && !SCENE.dragging && (now - sceneLastFrame) > 33) {
    sceneLastFrame = now;
    SCENE.yaw += 0.006;
    drawScene3D(state.lastPoints || []);
  }
  requestAnimationFrame(sceneRotateLoop);
}

function sceneInit() {
  const cv = $.scene3d;
  if (!cv) return;
  if ($.sceneWin) $.sceneWin.textContent = String(CHART_WINDOW_S);
  if ($.autoRotate) SCENE.auto = $.autoRotate.checked;

  const onDown = (x, y) => {
    SCENE.dragging = true;
    SCENE.lastX = x;
    SCENE.lastY = y;
  };
  const onMove = (x, y) => {
    if (!SCENE.dragging) return;
    const dx = x - SCENE.lastX;
    const dy = y - SCENE.lastY;
    SCENE.lastX = x;
    SCENE.lastY = y;
    SCENE.yaw += dx * 0.01;
    SCENE.pitch = Math.max(-1.45, Math.min(1.45, SCENE.pitch + dy * 0.01));
    drawScene3D(state.lastPoints || []);
  };
  const onUp = () => { SCENE.dragging = false; };

  cv.addEventListener('mousedown', (ev) => onDown(ev.clientX, ev.clientY));
  window.addEventListener('mousemove', (ev) => onMove(ev.clientX, ev.clientY));
  window.addEventListener('mouseup', onUp);

  cv.addEventListener('touchstart', (ev) => {
    const t = ev.touches[0];
    if (t) onDown(t.clientX, t.clientY);
  }, { passive: true });
  cv.addEventListener('touchmove', (ev) => {
    const t = ev.touches[0];
    if (!t) return;
    ev.preventDefault();
    onMove(t.clientX, t.clientY);
  }, { passive: false });
  cv.addEventListener('touchend', onUp);

  cv.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const factor = ev.deltaY > 0 ? 0.92 : 1.08;
    SCENE.zoom = Math.max(0.4, Math.min(3, SCENE.zoom * factor));
    drawScene3D(state.lastPoints || []);
  }, { passive: false });

  cv.addEventListener('dblclick', () => resetScene());
  if ($.resetView) $.resetView.addEventListener('click', () => resetScene());
  if ($.autoRotate) {
    $.autoRotate.addEventListener('change', () => { SCENE.auto = $.autoRotate.checked; });
  }
  // 窗口尺寸变化时按新尺寸重绘（正交投影，只需重算 scale）
  window.addEventListener('resize', () => drawScene3D(state.lastPoints || []));

  requestAnimationFrame(sceneRotateLoop);
  drawScene3D(state.lastPoints || []);
}

sceneInit();

/* ------------------------------------------------------------------ *
 *  数据采集历史（一行 = uploads 表里的一批数据；点开看这一批的原始采样点）
 *
 *  与「采集任务」分区的区别：任务表记的是「你让板端做的事」（下发/回执/完成），
 *  这里记的是「板端真的传回来的数据批次」—— 点数、批次起点、触发方式、来源 IP，
 *  以及每批的原始采样点和 CSV 导出。数据源就是 /api/v1/upload 写进去的
 *  uploads / samples 两张表，不额外落盘、不新增存储。
 *
 *  接口：GET /api/v1/uploads（列表，分页 + trigger 过滤）
 *        GET /api/v1/uploads/{id}（单批元数据 + 该批样本，带 t_abs_ms）
 *  样本量级：板端单批 ≤600 点（TASK_MAX_SAMPLES），详情一次取回（上限 5000），
 *  前端按 50 条分页显示，不再为翻页多开接口。
 * ------------------------------------------------------------------ */

const HIST = {
  limit: 20,        // 列表每页批次数（与 histLimit 下拉同步）
  offset: 0,        // 列表偏移（分页游标）
  total: 0,         // 满足条件的总批次数
  trigger: '',      // '' = 全部 / manual / periodic
  busy: false,      // 防重入（主轮询与手动刷新可能同时触发）
  openId: '',       // 当前打开的批次号（列表里高亮该行）
  detail: null,     // { upload, samples, truncated }
  page: 0,          // 详情里样本表的页码
  pageSize: 50,     // 详情里每页显示多少条样本
};

const HIST_SAMPLE_LIMIT = 5000;    // 单批样本取回上限（与服务端 UPLOAD_SAMPLE_MAX_LIMIT 同值）
const HIST_TRIGGER_CN = { manual: 'manual（按需采集）', periodic: 'periodic（周期上报）' };

/** 列表查询串：设备跟随顶部设备下拉；未选设备时列全部设备的批次 */
function histQuery() {
  const q = [];
  if (state.current) q.push('device_id=' + encodeURIComponent(state.current));
  if (HIST.trigger) q.push('trigger=' + encodeURIComponent(HIST.trigger));
  q.push('limit=' + HIST.limit);
  q.push('offset=' + Math.max(0, HIST.offset));
  return '/api/v1/uploads?' + q.join('&');
}

/** 拉列表并渲染（失败也要说清楚原因，而不是留一个空表） */
async function refreshHistory() {
  if (HIST.busy) return;
  HIST.busy = true;
  try {
    const data = await apiGet(histQuery());
    HIST.total = data.total || 0;
    HIST.offset = data.offset || 0;
    HIST.limit = data.limit || HIST.limit;
    renderHistoryList(data.uploads || []);
  } catch (e) {
    histSetBodyText('—（历史数据查询失败：' + e.message + '）');
    if ($.histInfo) $.histInfo.textContent = '· 查询失败';
    if ($.histBadge) { $.histBadge.className = 'badge err'; $.histBadge.textContent = '读取失败'; }
  } finally {
    HIST.busy = false;
  }
}

/** 列表空表 / 出错时的占位行 */
function histSetBodyText(text) {
  const tr = document.createElement('tr');
  const td = document.createElement('td');
  td.colSpan = 8;
  td.textContent = text;
  tr.appendChild(td);
  $.histBody.innerHTML = '';
  $.histBody.appendChild(tr);
}

/** 列表渲染：批号 / 接收时间 / 批次起点 / 点数 / 触发方式 / request_id / 来源 / 操作。
 *  所有文本走 textContent —— source / ip 等字段是上报方可控的自由文本。 */
function renderHistoryList(list) {
  if (!list.length) {
    histSetBodyText(state.current
      ? '—（该设备还没有采集记录；板端上传一批数据后这里就会出现）'
      : '—（还没有任何采集记录；设备开始上报后这里就会出现）');
  } else {
    const body = $.histBody;
    body.innerHTML = '';
    const frag = document.createDocumentFragment();
    for (const u of list) {
      const open = String(u.id) === String(HIST.openId);
      const tr = document.createElement('tr');
      if (open) tr.className = 'hist-open';
      const cells = [
        ['#' + u.id, 'upload_id=' + u.id],
        [u.received_at_str || '—', 'received_at=' + (u.received_at ?? '')],
        [u.ts_ms_str || '—', 'ts_ms=' + (u.ts_ms ?? '')],
        [(u.sample_count ?? '—') + ' 点', ''],
        [HIST_TRIGGER_CN[u.trigger] || (u.trigger || '—'), ''],
        [shortRid(u.request_id), u.request_id || '（周期批次不带任务号）'],
        [(u.source || '—') + (u.ip ? ' · ' + u.ip : ''),
         'source=' + (u.source || '—') + ' unit=' + (u.unit || '—') + ' ip=' + (u.ip || '—')],
      ];
      for (const [text, title] of cells) {
        const td = document.createElement('td');
        td.textContent = text;
        if (title) td.title = title;
        tr.appendChild(td);
      }
      const tdBtn = document.createElement('td');
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.dataset.uploadId = String(u.id);
      btn.textContent = open ? '刷新样本' : '查看样本';
      tdBtn.appendChild(btn);
      tr.appendChild(tdBtn);
      frag.appendChild(tr);
    }
    body.appendChild(frag);
  }

  if ($.histInfo) {
    $.histInfo.textContent = '· ' + (state.current || '全部设备') +
      ' · 共 ' + HIST.total + ' 批' +
      (HIST.total ? ' · 当前显示第 ' + (HIST.offset + 1) + '-' +
                    (HIST.offset + list.length) + ' 批' : '') +
      (HIST.trigger ? ' · 只看 ' + HIST.trigger : '');
  }
  if ($.histBadge) {
    $.histBadge.className = 'badge ' + (HIST.total ? 'ok' : 'off');
    $.histBadge.textContent = HIST.total + ' 批';
  }
  $.histPrevBtn.disabled = HIST.offset <= 0;
  $.histNextBtn.disabled = (HIST.offset + HIST.limit) >= HIST.total;
}

/** 打开某一批：元数据 + 原始波形 + 样本表（前端分页） */
async function openUploadDetail(id) {
  const sid = String(id || '');
  if (!/^\d+$/.test(sid)) return;
  HIST.openId = sid;
  HIST.page = 0;
  HIST.detail = null;
  $.histDetailCard.classList.remove('hidden');
  $.histDetailTitle.textContent = '· 批次 #' + sid + '（加载中…）';
  $.histDetailGrid.innerHTML = '';
  $.histCsvBtn.disabled = true;
  $.histSampleBody.innerHTML = '<tr><td colspan="6">加载中…</td></tr>';
  $.histSampleInfo.textContent = '';
  $.histSamplePrevBtn.disabled = true;
  $.histSampleNextBtn.disabled = true;
  try {
    const data = await apiGet('/api/v1/uploads/' + encodeURIComponent(sid) +
                              '?limit=' + HIST_SAMPLE_LIMIT);
    HIST.detail = {
      upload: data.upload || {},
      samples: data.samples || [],
      truncated: !!data.truncated,
    };
    renderUploadDetail();
  } catch (e) {
    $.histDetailTitle.textContent = '· 批次 #' + sid;
    $.histSampleBody.innerHTML = '';
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（读取失败：' + e.message + '）';
    tr.appendChild(td);
    $.histSampleBody.appendChild(tr);
    renderStatus('⚠ 读取历史批次 #' + sid + ' 失败：' + e.message, 'error');
  }
  refreshHistory();     // 让列表跟上（行高亮 / 按钮文案）
}

/** 详情里的一个「k / v」单元格（与页面上其它卡片同一套样式） */
function histKv(label, value, title) {
  const wrap = document.createElement('div');
  wrap.className = 'kv';
  const k = document.createElement('span');
  k.className = 'k';
  k.textContent = label;
  const v = document.createElement('span');
  v.className = 'v';
  v.textContent = value;
  if (title) v.title = title;
  wrap.appendChild(k);
  wrap.appendChild(v);
  return wrap;
}

/** 单批 X 轴的刻度步长：目标 6 格，取「好看的」数值 */
function histTickStep(target) {
  const steps = [0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 30, 60, 120, 300, 600];
  for (const s of steps) {
    if (s >= target) return s;
  }
  return 600;
}

function renderUploadDetail() {
  const d = HIST.detail;
  if (!d) return;
  const up = d.upload;
  const samples = d.samples;

  $.histDetailTitle.textContent = '· 批次 #' + up.id + ' · ' + (up.device_id || '—') +
    ' · 共 ' + samples.length + ' 点';

  const grid = $.histDetailGrid;
  grid.innerHTML = '';
  grid.appendChild(histKv('设备 ID', up.device_id || '—'));
  grid.appendChild(histKv('数据源 / 单位', (up.source || '—') + ' (' + (up.unit || '—') + ')'));
  grid.appendChild(histKv('本批样本数', (up.sample_count ?? '—') + ' 点'));
  grid.appendChild(histKv('批次起点 ts_ms', up.ts_ms_str || '—', 'ts_ms=' + (up.ts_ms ?? '')));
  grid.appendChild(histKv('服务端接收时间', up.received_at_str || '—',
                          'received_at=' + (up.received_at ?? '')));
  grid.appendChild(histKv('触发方式 trigger', HIST_TRIGGER_CN[up.trigger] || (up.trigger || '—')));
  grid.appendChild(histKv('任务号 request_id', up.request_id || '—（周期批次不带任务号）'));
  grid.appendChild(histKv('来源', (up.ip || '—') + ' · upload_id=' + up.id));

  // 波形用这一批的时长铺满 X 轴（实时波形那套固定 30 s 窗口不适合看单批）
  if ($.histChartUnit) $.histChartUnit.textContent = up.unit || 'm/s^2';
  const points = samples.map((s) => ({ t: s.t_abs_ms, ax: s.ax, ay: s.ay, az: s.az }));
  if (points.length >= 2) {
    const spanS = Math.max(0.05, (points[points.length - 1].t - points[0].t) / 1000);
    drawChart(points, {
      canvas: $.histChart,
      countEl: $.histChartCount,
      spanS: spanS,
      tickS: histTickStep(spanS / 6),
      xLabel: (s) => Math.max(0, spanS - s).toFixed(1) + 's',
    });
  } else {
    drawChart(points, { canvas: $.histChart, countEl: $.histChartCount });
  }

  $.histCsvBtn.disabled = !samples.length;
  renderUploadSamples();
}

/** 详情里的样本表：前端按 pageSize 分页（单批通常 ≤600 条） */
function renderUploadSamples() {
  const d = HIST.detail;
  if (!d) return;
  const total = d.samples.length;
  const pages = Math.max(1, Math.ceil(total / HIST.pageSize));
  HIST.page = Math.min(Math.max(0, HIST.page), pages - 1);
  const start = HIST.page * HIST.pageSize;
  const rows = d.samples.slice(start, start + HIST.pageSize);
  const body = $.histSampleBody;
  body.innerHTML = '';

  if (!total) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（这一批没有样本点）';
    tr.appendChild(td);
    body.appendChild(tr);
  } else {
    const frag = document.createDocumentFragment();
    for (const s of rows) {
      const tr = document.createElement('tr');
      for (const v of [s.seq, s.t_ms, s.t_abs_ms, fmtNum(s.ax), fmtNum(s.ay), fmtNum(s.az)]) {
        const td = document.createElement('td');
        td.textContent = v;
        tr.appendChild(td);
      }
      frag.appendChild(tr);
    }
    body.appendChild(frag);
  }
  $.histSampleInfo.textContent = total
    ? '· 第 ' + (start + 1) + '-' + (start + rows.length) + ' 条 / 共 ' + total + ' 条' +
      (d.truncated ? '（服务端只返回了前 ' + total + ' 条）' : '')
    : '';
  $.histSamplePrevBtn.disabled = HIST.page <= 0;
  $.histSampleNextBtn.disabled = HIST.page >= pages - 1;
}

function closeUploadDetail() {
  HIST.detail = null;
  HIST.openId = '';
  $.histDetailCard.classList.add('hidden');
  refreshHistory();     // 清掉行高亮与「刷新样本」文案
}

/** 导出这一批为 CSV：列名与板端 SD 卡 CSV 对齐，label 填触发方式 */
function histDownloadCsv() {
  const d = HIST.detail;
  if (!d || !d.samples.length) return;
  const up = d.upload || {};
  const lines = [
    '# device_id=' + (up.device_id || '') + ' upload_id=' + (up.id || '') +
      ' source=' + (up.source || '') + ' unit=' + (up.unit || '') +
      ' trigger=' + (up.trigger || ''),
    '# ts_ms=' + (up.ts_ms || '') + ' received_at=' + (up.received_at_str || ''),
    'label,timestamp_ms,accel_x,accel_y,accel_z',
  ];
  for (const s of d.samples) {
    lines.push([up.trigger || '', s.t_abs_ms, s.ax, s.ay, s.az].join(','));
  }
  // BOM：Windows 双击打开 CSV 时 Excel 才不会把中文/数字搞乱
  const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'imu_' + String(up.device_id || 'device').replace(/[^\w.-]+/g, '_') +
               '_batch' + (up.id || '') + '_' + String(up.ts_ms || '') + '.csv';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// ---- 历史记录分区的控件 ----
$.histTrigger.addEventListener('change', () => {
  HIST.trigger = $.histTrigger.value;
  HIST.offset = 0;
  refreshHistory();
});
$.histLimit.addEventListener('change', () => {
  HIST.limit = Number($.histLimit.value) || 20;
  HIST.offset = 0;
  refreshHistory();
});
$.histPrevBtn.addEventListener('click', () => {
  HIST.offset = Math.max(0, HIST.offset - HIST.limit);
  refreshHistory();
});
$.histNextBtn.addEventListener('click', () => {
  HIST.offset += HIST.limit;
  refreshHistory();
});
$.histRefreshBtn.addEventListener('click', () => refreshHistory());
$.histCloseBtn.addEventListener('click', () => closeUploadDetail());
$.histCsvBtn.addEventListener('click', () => histDownloadCsv());
$.histSamplePrevBtn.addEventListener('click', () => { HIST.page--; renderUploadSamples(); });
$.histSampleNextBtn.addEventListener('click', () => { HIST.page++; renderUploadSamples(); });

// 「查看样本」按钮是每行动态生成的，用事件委托接（避免每次渲染绑 N 个监听）
$.histBody.addEventListener('click', (ev) => {
  const btn = (ev.target && ev.target.closest) ? ev.target.closest('button[data-upload-id]') : null;
  if (btn) openUploadDetail(btn.dataset.uploadId);
});

/* ------------------------------------------------------------------ *
 *  语音任务助手
 *
 *  文字和录音不是两条业务链路：录音只负责把浏览器识别结果填进输入框，
 *  最终都走 POST /api/v1/agent/chat。每个请求带独立的 Agent request_id；
 *  「停止」会 Abort 当前 fetch、停止识别/播报，并请求服务端取消仍在轮询的
 *  设备任务。generation 单调递增，用来丢弃取消后才返回的迟到响应。
 * ------------------------------------------------------------------ */

const VOICE_SESSION_KEY = 'imu_voice_agent_session';
const VOICE_LOG_MAX = 40;
const SpeechRecognitionCtor = window.SpeechRecognition ||
                              window.webkitSpeechRecognition || null;

const VOICE = {
  generation: 0,
  busy: false,
  stopping: false,
  testingMic: false,
  requestId: '',
  taskRequestId: '',
  sessionId: '',
  startedAt: 0,
  firstFeedbackMs: null,
  agentResponseMs: null,
  abortController: null,
  recognition: null,
  listening: false,
  micVerified: false,
  recognitionToken: 0,
  recognitionError: '',
  captureRequestId: '',
  transcript: '',
  interimLogged: false,
  pendingOptions: [],
  logs: [],
  cancellationWarning: '',
};

try {
  VOICE.sessionId = window.sessionStorage.getItem(VOICE_SESSION_KEY) || '';
} catch (e) {
  VOICE.sessionId = '';
}

function voiceNewRequestId(prefix) {
  let token = '';
  try {
    token = window.crypto && window.crypto.randomUUID
      ? window.crypto.randomUUID()
      : (Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
  } catch (e) {
    token = Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
  }
  token = String(token).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 52);
  return (prefix || 'voice') + '-' + token;
}

function voiceClock(epochMs) {
  const d = new Date(epochMs || Date.now());
  const p = (n, width) => String(n).padStart(width || 2, '0');
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) +
         '.' + p(d.getMilliseconds(), 3);
}

function voiceElapsedMs() {
  return VOICE.startedAt ? Math.max(0, performance.now() - VOICE.startedAt) : null;
}

function voiceRefreshButtons() {
  const synthBusy = !!(window.speechSynthesis && window.speechSynthesis.speaking);
  if ($.voiceRecordBtn) {
    $.voiceRecordBtn.disabled = VOICE.busy || VOICE.stopping || VOICE.testingMic;
    $.voiceRecordBtn.classList.toggle('recording', VOICE.listening);
    $.voiceRecordBtn.setAttribute('aria-pressed', VOICE.listening ? 'true' : 'false');
    $.voiceRecordBtn.textContent = VOICE.listening ? '■ 停止录音' : '🎙 开始录音';
  }
  if ($.voiceSendBtn) {
    $.voiceSendBtn.disabled = VOICE.busy || VOICE.stopping || VOICE.testingMic || !$.voiceInput ||
                              !$.voiceInput.value.trim();
  }
  if ($.voiceStopBtn) {
    $.voiceStopBtn.disabled = VOICE.stopping ||
      (!VOICE.busy && !VOICE.listening && !synthBusy);
  }
  if ($.voiceSpeakStopBtn) {
    $.voiceSpeakStopBtn.disabled = !synthBusy;
  }
  if ($.voiceClearBtn) {
    $.voiceClearBtn.disabled = VOICE.stopping || VOICE.testingMic;
  }
  if ($.voiceMicTestBtn) {
    $.voiceMicTestBtn.disabled = VOICE.busy || VOICE.stopping || VOICE.testingMic;
  }
}

function voiceSetStage(label, cls, statusText) {
  if ($.voiceBadge) {
    $.voiceBadge.className = 'badge ' + (cls || 'off');
    $.voiceBadge.textContent = label || '空闲';
  }
  if ($.voiceStage) $.voiceStage.textContent = label || '空闲';
  if ($.voiceStatus && statusText !== undefined) $.voiceStatus.textContent = statusText;
  if ($.voiceStatusLine && statusText !== undefined) {
    $.voiceStatusLine.textContent = statusText || '';
  }
  voiceRefreshButtons();
}

function voiceSetLatency() {
  if (!$.voiceLatency) return;
  const parts = [];
  if (VOICE.firstFeedbackMs !== null) {
    parts.push('本地反馈 ' + Math.round(VOICE.firstFeedbackMs) + ' ms');
  }
  if (VOICE.agentResponseMs !== null) {
    parts.push('Agent 完成 ' + Math.round(VOICE.agentResponseMs) + ' ms');
  } else if (VOICE.startedAt) {
    parts.push('已等待 ' + Math.round(voiceElapsedMs()) + ' ms');
  }
  $.voiceLatency.textContent = parts.length ? parts.join(' · ') : '—';
}

function voiceAddBubble(role, text) {
  if (!$.voiceThread || !text) return;
  const bubble = document.createElement('div');
  bubble.className = 'voice-bubble ' + role;
  bubble.textContent = text;
  $.voiceThread.appendChild(bubble);
  $.voiceThread.scrollTop = $.voiceThread.scrollHeight;
}

function voiceSetOptions(options) {
  VOICE.pendingOptions = Array.isArray(options) ? options.slice() : [];
  if (!$.voiceOptions) return;
  $.voiceOptions.innerHTML = '';
  VOICE.pendingOptions.forEach((choice) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = choice;
    btn.addEventListener('click', () => voiceSubmit(choice, {
      clarify: true,
      inputSource: '澄清选项',
    }));
    $.voiceOptions.appendChild(btn);
  });
}

function voiceRenderLog() {
  if (!$.voiceLogBody) return;
  if (!VOICE.logs.length) {
    $.voiceLogBody.innerHTML = '<tr><td colspan="5">—（尚未发起语音或文字任务）</td></tr>';
  } else {
    $.voiceLogBody.innerHTML = '';
    const frag = document.createDocumentFragment();
    for (const item of VOICE.logs) {
      const tr = document.createElement('tr');
      const values = [
        voiceClock(item.at),
        shortRid(item.requestId || '—'),
        item.phase,
        item.detail || '—',
        item.elapsedMs === null || item.elapsedMs === undefined
          ? '—' : Math.round(item.elapsedMs) + ' ms',
      ];
      values.forEach((value, idx) => {
        const td = document.createElement('td');
        td.textContent = value;
        if (idx === 1 && item.requestId) td.title = item.requestId;
        tr.appendChild(td);
      });
      frag.appendChild(tr);
    }
    $.voiceLogBody.appendChild(frag);
  }
  if ($.voiceLogInfo) {
    $.voiceLogInfo.textContent = '· 已记录 ' + VOICE.logs.length + ' 条';
  }
}

function voiceLog(phase, detail, requestId) {
  VOICE.logs.unshift({
    at: Date.now(),
    requestId: requestId || VOICE.requestId || '',
    phase: phase,
    detail: detail || '',
    elapsedMs: voiceElapsedMs(),
  });
  if (VOICE.logs.length > VOICE_LOG_MAX) VOICE.logs.length = VOICE_LOG_MAX;
  voiceRenderLog();
}

/**
 * 按服务端响应里的「实际解析模式」刷新状态栏：配置成 llm 但调用失败回退时，
 * 这里必须如实显示「关键词回退」和回退原因，不能只显示启动时的配置。
 */
function applyActualParserMode(data) {
  if (!data || !$.voiceNluState) return;
  const mode = data.parser_mode;
  if (!mode) return;
  const reason = data.fallback_reason || '';
  if (mode === 'llm') {
    $.voiceNluState.textContent = 'LLM · 实际解析';
    $.voiceNluState.title = '本次响应实际由语言模型解析' +
      (data.parser_model ? '：' + data.parser_model : '');
  } else {
    $.voiceNluState.textContent = '关键词回退';
    $.voiceNluState.title = '本次响应实际使用本地关键词解析' +
      (reason ? '：' + reason : '');
  }
  $.voiceNluState.dataset.parserMode = mode;
  if (reason) $.voiceNluState.dataset.fallbackReason = reason;
  else delete $.voiceNluState.dataset.fallbackReason;
}

async function refreshAgentStatus() {
  if (!$.voiceNluState) return;
  try {
    const data = await apiGet('/api/v1/agent/status');
    if (data.mode === 'llm') {
      $.voiceNluState.textContent = 'LLM · ' + (data.model || data.provider);
      $.voiceNluState.title =
        '真实语言模型已配置：' + data.provider + ' / ' + data.api_base_url;
    } else {
      $.voiceNluState.textContent = '关键词回退';
      $.voiceNluState.title = data.fallback_reason ||
        '真实语言模型未配置，使用本地安全关键词解析';
    }
  } catch (e) {
    $.voiceNluState.textContent = '状态读取失败';
    $.voiceNluState.title = e.message;
  }
}

async function refreshMicPermission() {
  if (!$.voiceMicPermission) return;
  const set = (text, title) => {
    $.voiceMicPermission.textContent = text;
    $.voiceMicPermission.title = title || text;
  };
  // 非安全上下文下 permissions.query('microphone') 恒返回 denied，
  // 直接显示“已拒绝”会误导成用户点了拒绝，这里先判安全上下文。
  if (!window.isSecureContext) {
    set('需 HTTPS',
        '当前页面不是安全上下文（HTTP 且非 localhost），浏览器禁用麦克风。' +
        '请改用下方「板端麦克风」或文字输入。');
    return;
  }
  if (!navigator.permissions || !navigator.permissions.query) {
    set('由浏览器询问', '当前浏览器不支持 Permissions API，录音时会直接请求权限');
    return;
  }
  try {
    const result = await navigator.permissions.query({ name: 'microphone' });
    const labels = {
      granted: '已允许',
      prompt: '未选择',
      denied: '已拒绝',
    };
    set(labels[result.state] || result.state,
        '麦克风权限状态：' + result.state + '；页面来源：' + window.location.origin);
    result.onchange = () => {
      set(labels[result.state] || result.state,
          '麦克风权限状态：' + result.state + '；页面来源：' + window.location.origin);
    };
  } catch (e) {
    set('由浏览器询问', '无法读取麦克风权限；录音时会请求。' + e.message);
  }
}

function voicePersistSession() {
  try {
    if (VOICE.sessionId) {
      window.sessionStorage.setItem(VOICE_SESSION_KEY, VOICE.sessionId);
    } else {
      window.sessionStorage.removeItem(VOICE_SESSION_KEY);
    }
  } catch (e) {
    /* 隐私模式忽略 */
  }
}

function voiceStopSpeech(silent) {
  const hadSpeech = !!(window.speechSynthesis &&
                       (window.speechSynthesis.speaking ||
                        window.speechSynthesis.pending));
  if (window.speechSynthesis) window.speechSynthesis.cancel();
  if ($.voiceSpeechState) $.voiceSpeechState.textContent = '已停止';
  if (hadSpeech && !silent) {
    voiceLog('播报停止', '用户停止浏览器语音合成');
  }
  voiceRefreshButtons();
}

function voiceSpeak(text) {
  if (!text || !window.speechSynthesis || !window.SpeechSynthesisUtterance) {
    if ($.voiceSpeechState) $.voiceSpeechState.textContent = '当前浏览器不支持播报';
    return;
  }
  voiceStopSpeech(true);
  const speechText = String(text).replace(/[`*#]/g, '').trim();
  if (!speechText) return;
  const utter = new SpeechSynthesisUtterance(speechText);
  utter.lang = 'zh-CN';
  utter.rate = 1.02;
  utter.onstart = () => {
    if ($.voiceSpeechState) $.voiceSpeechState.textContent = '播报中';
    voiceLog('播报开始', '浏览器语音合成');
    voiceRefreshButtons();
  };
  utter.onend = () => {
    if ($.voiceSpeechState) $.voiceSpeechState.textContent = '已完成';
    voiceLog('播报完成', '浏览器语音合成');
    voiceRefreshButtons();
  };
  utter.onerror = (ev) => {
    if ($.voiceSpeechState) $.voiceSpeechState.textContent = '播报失败';
    voiceLog('播报异常', ev.error || 'unknown');
    voiceRefreshButtons();
  };
  if ($.voiceSpeechState) $.voiceSpeechState.textContent = '准备播报';
  window.speechSynthesis.speak(utter);
  voiceRefreshButtons();
}

function voiceStopRecognition(abort) {
  const rec = VOICE.recognition;
  VOICE.listening = false;
  // graceful stop 仍允许浏览器补发最后一帧 final result 和 onend；
  // abort 才递增 token，让已经切走/清空的回调彻底失效。
  if (abort) VOICE.recognitionToken++;
  if (rec) {
    try {
      if (abort) rec.abort(); else rec.stop();
    } catch (e) {
      /* 已经结束 */
    }
  }
  voiceRefreshButtons();
}

async function voiceTestMicrophone(forRecognition) {
  if (VOICE.testingMic) return false;
  if (!window.isSecureContext) {
    voiceSetStage('需板端麦克风', 'warn',
                  '当前页面是 HTTP 非安全上下文，浏览器麦克风在 VPS 上不可用。' +
                  '请改用下方「板端麦克风」：按板子 BOOT 键（LCD 显示 Voice: rec 5s）后对着板载麦克风说话；或直接用文字输入。');
    return false;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    voiceSetStage('无录音接口', 'err',
                  '当前浏览器没有提供 getUserMedia，不能测试或使用麦克风。');
    return false;
  }

  VOICE.testingMic = true;
  voiceRefreshButtons();
  voiceSetStage('测试麦克风', 'warn',
                forRecognition ? '正在检查麦克风，随后开始识别…'
                               : '正在请求麦克风并读取设备参数…');
  let stream = null;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: true,
      video: false,
    });
    const track = stream.getAudioTracks()[0];
    if (!track) throw new DOMException('没有可用的音频轨道', 'NotFoundError');
    const settings = track.getSettings ? track.getSettings() : {};
    const detail = [
      '设备=' + (track.label || '默认麦克风'),
      settings.sampleRate ? '采样率=' + settings.sampleRate + ' Hz' : '',
      settings.channelCount ? '声道=' + settings.channelCount : '',
      track.readyState ? '状态=' + track.readyState : '',
    ].filter(Boolean).join('；');
    if ($.voiceMicPermission) $.voiceMicPermission.textContent = '已允许';
    VOICE.micVerified = true;
    voiceLog('麦克风测试', detail,
             VOICE.requestId || VOICE.captureRequestId || 'microphone-test');
    if (!forRecognition) {
      voiceSetStage('麦克风正常', 'ok', detail + '。麦克风已释放，可以开始录音。');
    }
    return true;
  } catch (e) {
    const name = e && e.name ? e.name : 'UnknownError';
    const messages = {
      NotAllowedError: '麦克风权限被拒绝。请允许该网站使用麦克风，并检查 Windows 隐私设置。',
      PermissionDeniedError: '麦克风权限被拒绝。请允许该网站使用麦克风。',
      NotFoundError: '系统没有检测到可用的麦克风。请连接或启用输入设备，并在 Windows“声音设置 → 输入”中确认有活动设备。',
      DevicesNotFoundError: '系统没有检测到可用的麦克风。',
      NotReadableError: '麦克风存在但无法读取，可能被其他程序占用或驱动异常。',
      TrackStartError: '麦克风无法启动，可能被其他程序占用。',
      OverconstrainedError: '当前麦克风不满足请求的音频参数。',
      SecurityError: '浏览器安全策略阻止麦克风，请使用 localhost 或 HTTPS。',
      AbortError: '麦克风启动被系统中止，请检查设备和驱动。',
    };
    if ((name === 'NotAllowedError' || name === 'PermissionDeniedError') &&
        $.voiceMicPermission) {
      $.voiceMicPermission.textContent = '已拒绝';
    }
    VOICE.micVerified = false;
    voiceSetStage('麦克风不可用', 'err',
                  (messages[name] || ('麦克风测试失败：' + (e.message || name))) +
                  '（' + name + '）');
    voiceLog('麦克风测试失败', name + ' · ' + (e.message || ''),
             VOICE.requestId || VOICE.captureRequestId || 'microphone-test');
    return false;
  } finally {
    if (stream) stream.getTracks().forEach((track) => track.stop());
    VOICE.testingMic = false;
    voiceRefreshButtons();
  }
}

async function voiceStartRecognition() {
  if (VOICE.busy || VOICE.stopping) return;
  if (!SpeechRecognitionCtor) {
    voiceSetStage('不支持识别', 'warn',
                  '当前浏览器不支持语音识别，请继续使用文字输入。');
    voiceLog('识别不可用', '缺少 SpeechRecognition 或 webkitSpeechRecognition');
    return;
  }
  if (!window.isSecureContext) {
    voiceSetStage('需板端麦克风', 'warn',
                  '当前页面是 HTTP 非安全上下文，浏览器麦克风在 VPS 上不可用。' +
                  '请改用下方「板端麦克风」：按板子 BOOT 键（LCD 显示 Voice: rec 5s）后对着板载麦克风说话；或直接用文字输入。');
    voiceLog('识别不可用', '页面不是 secure context，请用板端麦克风');
    return;
  }
  if (VOICE.listening) {
    voiceStopRecognition(false);
    return;
  }
  const micReady = await voiceTestMicrophone(true);
  if (!micReady) return;

  VOICE.captureRequestId = VOICE.captureRequestId || voiceNewRequestId('speech');
  VOICE.requestId = VOICE.captureRequestId;
  if ($.voiceRequestId) {
    $.voiceRequestId.textContent = shortRid(VOICE.requestId);
    $.voiceRequestId.title = VOICE.requestId;
  }
  VOICE.transcript = '';
  VOICE.interimLogged = false;
  VOICE.recognitionError = '';
  VOICE.recognitionToken++;
  const token = VOICE.recognitionToken;
  const rec = new SpeechRecognitionCtor();
  VOICE.recognition = rec;
  rec.lang = 'zh-CN';
  rec.interimResults = true;
  rec.continuous = false;
  rec.maxAlternatives = 1;

  rec.onstart = () => {
    if (token !== VOICE.recognitionToken) return;
    VOICE.listening = true;
    if ($.voiceMicPermission) $.voiceMicPermission.textContent = '已允许';
    voiceSetStage('录音 / 识别中', 'warn',
                  '正在使用浏览器麦克风录音并识别，再点一次按钮可停止。');
    voiceLog('录音开始', '音频源=浏览器麦克风；识别=Web Speech API',
             VOICE.captureRequestId);
    voiceRefreshButtons();
  };

  rec.onresult = (event) => {
    if (token !== VOICE.recognitionToken) return;
    let finalText = '';
    let interimText = '';
    for (let i = event.resultIndex; i < event.results.length; i++) {
      const part = event.results[i];
      if (part.isFinal) finalText += part[0].transcript;
      else interimText += part[0].transcript;
    }
    if (finalText) {
      VOICE.transcript += finalText;
      voiceLog('识别结果', finalText.trim(), VOICE.captureRequestId);
    } else if (interimText && !VOICE.interimLogged) {
      VOICE.interimLogged = true;
      voiceLog('识别中间结果', interimText.trim(), VOICE.captureRequestId);
    }
    if ($.voiceInput) {
      $.voiceInput.value = (VOICE.transcript + interimText).trim();
    }
    voiceSetStage('识别中', 'warn',
                  interimText ? '识别中：' + interimText.trim()
                              : '已识别，等待录音结束。');
    voiceRefreshButtons();
  };

  rec.onerror = (event) => {
    if (token !== VOICE.recognitionToken) return;
    VOICE.listening = false;
    VOICE.recognitionError = event.error || 'unknown';
    if (event.error === 'not-allowed' && !VOICE.micVerified &&
        $.voiceMicPermission) {
      $.voiceMicPermission.textContent = '已拒绝';
    }
    let message;
    if (event.error === 'service-not-allowed' ||
        (event.error === 'not-allowed' && VOICE.micVerified)) {
      message = '麦克风硬件已通过测试，但当前浏览器的 Web Speech 语音识别服务不可用或被禁用。请尝试新版 Edge/Chrome，或改用文字输入。';
    } else if (event.error === 'not-allowed') {
      message = '麦克风权限被拒绝（not-allowed）。请点地址栏左侧站点图标 → 网站权限 → 麦克风 → 允许；再到 Windows“隐私和安全性 → 麦克风”允许浏览器访问，修改后刷新页面。';
    } else {
      message = '语音识别失败（' + (event.error || 'unknown') + '），可改用文字输入。';
    }
    voiceSetStage('识别异常', 'err', message);
    voiceLog('识别异常', event.error || 'unknown', VOICE.captureRequestId);
    voiceRefreshButtons();
  };

  rec.onend = () => {
    if (token !== VOICE.recognitionToken) return;
    VOICE.listening = false;
    VOICE.recognition = null;
    if (VOICE.recognitionError) {
      voiceRefreshButtons();
      return;
    }
    const text = ($.voiceInput && $.voiceInput.value || VOICE.transcript).trim();
    if (text) {
      voiceSetStage('识别完成', 'ok',
                    '识别文字已填入输入框；确认无误后点击“发送任务”。');
      voiceLog('录音结束', '识别文字已进入输入框', VOICE.captureRequestId);
    } else {
      voiceSetStage('空闲', 'off',
                    '没有识别到文字，请重试录音或直接输入文字。');
      voiceLog('录音结束', '未得到识别文字', VOICE.captureRequestId);
    }
    voiceRefreshButtons();
  };

  try {
    rec.start();
  } catch (e) {
    VOICE.listening = false;
    voiceSetStage('识别异常', 'err', '无法启动麦克风：' + e.message);
    voiceLog('识别异常', e.message, VOICE.captureRequestId);
    voiceRefreshButtons();
  }
}

async function voiceCancelOnServer(requestId) {
  if (!requestId) return { cancelled: false, missing: true };
  let res;
  try {
    const options = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ request_id: requestId }),
      cache: 'no-store',
      keepalive: true,
    };
    if (window.AbortSignal && AbortSignal.timeout) {
      options.signal = AbortSignal.timeout(3000);
    }
    res = await fetch('/api/v1/agent/cancel', options);
  } catch (e) {
    throw new Error('取消请求未送达：' + e.message);
  }
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    throw new Error((data && data.error) || ('取消接口返回 ' + res.status));
  }
  return data || { cancelled: false };
}

async function voiceStopCurrent(reason) {
  if (VOICE.stopping) return;
  VOICE.stopping = true;
  VOICE.cancellationWarning = '';
  const requestId = VOICE.requestId;
  const taskActive = VOICE.busy || VOICE.listening;
  const speechActive = !!(window.speechSynthesis &&
                          window.speechSynthesis.speaking);
  VOICE.generation++;
  VOICE.busy = false;
  voiceStopRecognition(true);
  voiceStopSpeech(true);
  if (VOICE.abortController) {
    try { VOICE.abortController.abort(); } catch (e) { /* 忽略 */ }
    VOICE.abortController = null;
  }
  voiceSetOptions([]);
  if (taskActive) {
    voiceLog('取消中', reason || '用户停止当前任务', requestId);
    voiceSetStage('正在取消', 'warn', '界面已停止；正在等待服务端确认取消…');
  } else if (speechActive) {
    voiceLog('播报停止', reason || '用户停止播报', requestId);
    voiceAddBubble('system', '已停止播报。');
  }
  let cancellationNote = '';
  if (taskActive && requestId) {
    try {
      const data = await voiceCancelOnServer(requestId);
      if (data.cancelled) {
        voiceLog('取消确认', '服务端已取消等待并处理设备任务', requestId);
        voiceAddBubble('system',
          '服务端已确认取消，迟到的结果不会再覆盖当前界面。');
        cancellationNote = '服务端已确认取消，已回到空闲。';
      } else {
        voiceLog('取消未确认', '请求可能已完成或已不存在', requestId);
        voiceAddBubble('system',
          '界面已停止；该请求可能已经完成，因此服务端没有可取消的任务。');
        cancellationNote = '界面已停止；请求可能已经完成。';
      }
    } catch (e) {
      voiceLog('取消异常', e.message, requestId);
      voiceAddBubble('system',
        '界面已停止，但服务端取消未确认；设备任务可能仍在执行。');
      cancellationNote = '界面已停止；服务端取消未确认，设备任务可能继续。';
      VOICE.cancellationWarning = cancellationNote;
    }
  }
  VOICE.firstFeedbackMs = null;
  VOICE.agentResponseMs = null;
  VOICE.startedAt = 0;
  VOICE.stopping = false;
  voiceSetLatency();
  voiceSetStage('空闲', 'off',
                cancellationNote || '已回到空闲，可重新输入或录音。');
  voiceRefreshButtons();
}

async function voiceClearAssistant() {
  await voiceStopCurrent('清空并重新输入');
  const cancellationWarning = VOICE.cancellationWarning;
  VOICE.generation++;
  VOICE.requestId = '';
  VOICE.taskRequestId = '';
  VOICE.sessionId = '';
  VOICE.captureRequestId = '';
  VOICE.transcript = '';
  VOICE.logs = [];
  VOICE.pendingOptions = [];
  voicePersistSession();
  if ($.voiceInput) $.voiceInput.value = '';
  if ($.voiceThread) {
    $.voiceThread.innerHTML = '';
    voiceAddBubble('system',
      '会话已清空。可以输入文字，或点击“开始录音”发起一次新任务。');
    if (cancellationWarning) {
      voiceAddBubble('system', cancellationWarning);
    }
  }
  if ($.voiceRequestId) $.voiceRequestId.textContent = '—';
  if ($.voiceTaskRid) $.voiceTaskRid.textContent = '—';
  if ($.voiceLatency) $.voiceLatency.textContent = '—';
  if ($.voiceSpeechState) $.voiceSpeechState.textContent = '空闲';
  voiceSetOptions([]);
  voiceRenderLog();
  voiceSetStage('空闲', cancellationWarning ? 'warn' : 'off',
                cancellationWarning ||
                '会话已清空，等待新的文字或语音输入。');
  VOICE.cancellationWarning = '';
  voiceRefreshButtons();
}

async function voiceSubmit(text, options) {
  options = options || {};
  const message = String(text || '').trim();
  if (!message) {
    voiceSetStage('等待输入', 'warn', '请输入任务文字，或先点击“开始录音”。');
    if ($.voiceInput) $.voiceInput.focus();
    return;
  }
  if (VOICE.busy) {
    voiceSetStage('任务进行中', 'warn',
                  '当前任务仍在执行。先点“停止当前任务”，再输入下一条。');
    return;
  }
  if (VOICE.stopping) {
    voiceSetStage('正在取消', 'warn', '请等待服务端取消结果后再发送下一条任务。');
    return;
  }
  if (options.clarify && !VOICE.sessionId) {
    voiceSetStage('澄清上下文失效', 'err', '没有待澄清会话，请重新输入任务。');
    return;
  }

  voiceStopSpeech(true);
  if (VOICE.listening) voiceStopRecognition(false);
  const requestId = VOICE.captureRequestId || voiceNewRequestId('voice');
  VOICE.captureRequestId = '';
  VOICE.requestId = requestId;
  VOICE.taskRequestId = '';
  VOICE.generation++;
  const generation = VOICE.generation;
  const controller = new AbortController();
  VOICE.abortController = controller;
  VOICE.busy = true;
  VOICE.startedAt = performance.now();
  VOICE.firstFeedbackMs = null;
  VOICE.abortController = controller;
  voiceSetOptions([]);
  if ($.voiceRequestId) {
    $.voiceRequestId.textContent = shortRid(requestId);
    $.voiceRequestId.title = requestId;
  }
  if ($.voiceTaskRid) $.voiceTaskRid.textContent = '—';
  voiceAddBubble('user', message);
  voiceLog('输入完成', (options.inputSource || '文字输入') +
           ' · ' + message, requestId);
  voiceSetStage('任务执行中', 'warn',
                '已收到输入，正在解析意图并等待任务结果…');
  VOICE.firstFeedbackMs = voiceElapsedMs();
  voiceLog('首次反馈', '界面进入“任务执行中”', requestId);
  voiceSetLatency();
  voiceRefreshButtons();

  const endpoint = options.clarify ? '/api/v1/agent/clarify' : '/api/v1/agent/chat';
  const body = options.clarify
    ? { session_id: VOICE.sessionId, choice: message, request_id: requestId }
    : { message: message, session_id: VOICE.sessionId,
        device_id: state.current || '', request_id: requestId };

  try {
    let res;
    try {
      res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
        signal: controller.signal,
      });
    } catch (e) {
      if (e.name === 'AbortError') throw e;
      throw new Error('无法连接 Agent 服务：' + e.message);
    }
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (generation !== VOICE.generation) return;
    if (!res.ok) {
      throw new Error((data && data.error) || ('接口返回 ' + res.status));
    }
    if (!data) throw new Error('Agent 响应不是合法 JSON');
    VOICE.agentResponseMs = voiceElapsedMs();
    applyActualParserMode(data);

    if (data.session_id) {
      VOICE.sessionId = data.session_id;
      voicePersistSession();
    }
    if (data.request_id && data.request_id !== requestId) {
      voiceLog('请求号异常', '响应 request_id=' + data.request_id, requestId);
    }

    const status = data.status || 'failure';
    const reply = data.message || 'Agent 未返回消息。';
    const task = data.data && data.data.task ? data.data.task : null;
    const taskRequestId = (task && task.request_id) ||
                          (data.data && data.data.task_request_id) || '';
    if (taskRequestId) {
      VOICE.taskRequestId = taskRequestId;
      if ($.voiceTaskRid) {
        $.voiceTaskRid.textContent = shortRid(taskRequestId);
        $.voiceTaskRid.title = taskRequestId;
      }
    }

    if (data.type === 'clarification' || status === 'ambiguous') {
      voiceSetStage('需要澄清', 'warn', '请选择一项，或重新输入更明确的任务。');
      voiceSetOptions(data.options || []);
    } else if (status === 'cancelled') {
      voiceSetStage('已取消', 'off', reply);
    } else if (status === 'success') {
      voiceSetStage('已完成', 'ok', reply);
    } else if (status === 'no_evidence') {
      voiceSetStage('等待设备证据', 'warn', reply);
    } else if (status === 'not_found') {
      voiceSetStage('未找到数据', 'warn', reply);
    } else {
      voiceSetStage('执行失败', 'err', reply);
    }
    voiceAddBubble('assistant', reply);
    voiceLog('任务响应', status + (data.elapsed_ms !== undefined
      ? ' · 服务端 ' + data.elapsed_ms + ' ms' : '') +
      (data.parser_mode ? ' · 解析 ' + data.parser_mode +
        (data.fallback_reason ? '（' + data.fallback_reason + '）' : '') : ''),
      requestId);
    voiceSetLatency();
    if ($.voiceAutoSpeak && $.voiceAutoSpeak.checked) voiceSpeak(reply);
  } catch (e) {
    if (generation !== VOICE.generation || e.name === 'AbortError') return;
    VOICE.agentResponseMs = voiceElapsedMs();
    const reply = '请求失败：' + e.message;
    voiceSetStage('执行失败', 'err', reply);
    voiceAddBubble('assistant', reply);
    voiceLog('请求异常', e.message, requestId);
  } finally {
    if (generation === VOICE.generation) {
      VOICE.busy = false;
      VOICE.abortController = null;
      voiceSetLatency();
      voiceRefreshButtons();
    }
  }
}

function initVoiceAssistant() {
  if (!$.voiceInput) return;
  const ttsSupported = !!(window.speechSynthesis &&
                          window.SpeechSynthesisUtterance);
  if ($.voiceRecognizer) {
    $.voiceRecognizer.textContent = SpeechRecognitionCtor
      ? 'Web Speech（浏览器）' : '不支持，使用文字';
  }
  if ($.voiceSupport) {
    const sttText = !SpeechRecognitionCtor ? '当前浏览器不支持'
      : (window.isSecureContext ? '可用（zh-CN）' : '需 HTTPS（当前页面不可用）');
    $.voiceSupport.textContent =
      '语音识别：' + sttText +
      '；语音播报：' + (ttsSupported ? '可用' : '当前浏览器不支持') +
      '。首次录音时浏览器会请求麦克风权限。' +
      (window.isSecureContext
        ? ' 当前页面满足安全上下文要求。'
        : ' 当前页面不是安全上下文；浏览器麦克风不可用，请用下方「板端麦克风」或文字输入。') +
      ' 当前来源：' + window.location.origin + '。';
  }
  if (!ttsSupported && $.voiceAutoSpeak) $.voiceAutoSpeak.checked = false;

  $.voiceRecordBtn.addEventListener('click', voiceStartRecognition);
  $.voiceMicTestBtn.addEventListener('click', () => {
    void voiceTestMicrophone(false);
  });
  $.voiceSendBtn.addEventListener('click', () => {
    voiceSubmit($.voiceInput.value, { inputSource: '文字输入' });
  });
  $.voiceStopBtn.addEventListener('click', () => {
    void voiceStopCurrent('用户停止');
  });
  $.voiceClearBtn.addEventListener('click', () => {
    void voiceClearAssistant();
  });
  $.voiceSpeakStopBtn.addEventListener('click', () => voiceStopSpeech(false));
  $.voiceInput.addEventListener('input', voiceRefreshButtons);
  $.voiceInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
      ev.preventDefault();
      voiceSubmit($.voiceInput.value, { inputSource: '文字输入' });
    }
  });
  window.addEventListener('beforeunload', () => {
    if (VOICE.requestId && navigator.sendBeacon) {
      const payload = new Blob(
        [JSON.stringify({ request_id: VOICE.requestId })],
        { type: 'application/json' });
      const queued = navigator.sendBeacon(resUrl('/api/v1/agent/cancel'), payload);
      if (!queued) void voiceCancelOnServer(VOICE.requestId);
    } else if (VOICE.requestId) {
      void voiceCancelOnServer(VOICE.requestId);
    }
    voiceStopRecognition(true);
    voiceStopSpeech(true);
  });
  voiceRenderLog();
  voiceSetStage('空闲', 'off', '可以输入文字，或点击“开始录音”');
  void refreshAgentStatus();
  void refreshMicPermission();
}

initVoiceAssistant();

/* ------------------------------------------------------------------ *
 *  板端麦克风（ESP32-S3-EYE → 服务端离线识别）
 *
 *  与上面的浏览器录音是两条独立入口，最终汇到同一个 voiceSubmit()：
 *    板端 BOOT 键录音 → POST /api/v1/voice → 服务端 Vosk 识别
 *    → 本页轮询 GET /api/v1/voice/latest?after_id= → 填输入框（可选自动发送）
 *
 *  游标 last_id 存 sessionStorage：刷新页面不会把旧语音重新执行一遍；
 *  服务端库被重置（id 变小）时自动把游标拉回最新，不会永久卡死。
 * ------------------------------------------------------------------ */
const BOARD_VOICE_POLL_MS = 1500;
const BOARD_VOICE_LAST_KEY = 'imu_board_voice_last_id';

const BOARD_VOICE = {
  lastId: 0,
  primed: false,
  polling: false,
  timer: null,
  // 已到终态、但前面还有等待识别的记录挡着游标时先记下，避免重复处理
  finalized: {},
  pendingNotified: {},
};
// VPS 容器不装 vosk：录音先落库为 asr_unavailable，等本机 worker 回写后才终态。
// 这两个状态只代表「排队识别中」，不能当失败立刻报错。
const BOARD_VOICE_PENDING = { asr_unavailable: 1, error: 1 };

try {
  BOARD_VOICE.lastId = Number(
    window.sessionStorage.getItem(BOARD_VOICE_LAST_KEY) || 0) || 0;
} catch (e) {
  BOARD_VOICE.lastId = 0;
}

function boardVoiceSetLine(text) {
  if ($.boardVoiceStatusLine) $.boardVoiceStatusLine.textContent = text || '';
}

function boardVoiceSaveCursor() {
  try {
    window.sessionStorage.setItem(BOARD_VOICE_LAST_KEY, String(BOARD_VOICE.lastId));
  } catch (e) { /* 隐私模式忽略 */ }
}

/** 把一条板端识别记录渲染到卡片（不触发任务） */
function boardVoiceRenderNote(note) {
  if (!note) return;
  if ($.boardVoiceRid) {
    $.boardVoiceRid.textContent = shortRid(note.request_id);
    $.boardVoiceRid.title = note.request_id;
  }
  if ($.boardVoiceText) {
    $.boardVoiceText.textContent = note.text || ('（' + (note.status || '—') + '）');
    $.boardVoiceText.title = note.text || '';
  }
  if ($.boardVoiceMeta) {
    const ms = (note.duration_ms === null || note.duration_ms === undefined)
      ? '—' : (note.duration_ms + ' ms');
    $.boardVoiceMeta.textContent = ms + ' · ' + (note.sample_rate || '—') + ' Hz · ' +
      (note.source === 'upload' ? '网页上传' : '板端') +
      (note.created ? ' · ' + note.created : '');
  }
  if ($.boardVoiceAudio) {
    $.boardVoiceAudio.textContent = '';
    if (note.audio_url) {
      const a = document.createElement('a');
      a.href = resUrl(note.audio_url);
      a.target = '_blank';
      a.rel = 'noopener';
      a.textContent = '▶ 回放';
      $.boardVoiceAudio.appendChild(a);
    } else {
      $.boardVoiceAudio.textContent = '—';
    }
  }
}

/** 读取识别引擎状态（缺库/缺模型时这里给出可执行提示） */
async function refreshBoardVoiceStatus() {
  if (!$.boardVoiceBadge) return null;
  try {
    const data = await apiGet('/api/v1/voice/status');
    const ready = !!data.ready;
    $.boardVoiceBadge.className = 'badge ' + (ready ? 'ok' : 'warn');
    $.boardVoiceBadge.textContent = ready ? '就绪' : '未就绪';
    if ($.boardVoiceEngine) {
      $.boardVoiceEngine.textContent =
        (data.engine || 'none') +
        (data.vosk_installed ? ' · vosk 已安装' : ' · 未安装 vosk') +
        (data.model_present ? ' · 模型已就位' : ' · 缺中文模型');
      $.boardVoiceEngine.title = data.model_dir || '';
    }
    if ($.boardVoiceHint) $.boardVoiceHint.textContent = data.detail || '';
    if (data.last_note) {
      boardVoiceRenderNote(data.last_note);
      // 首次打开 / 服务端库被重建：把游标对齐到最新一条，不回放历史；
      // 最新一条还在等 worker 识别时停在它前面，让轮询等到终态再填输入框
      if (!BOARD_VOICE.lastId || data.last_note.note_id < BOARD_VOICE.lastId) {
        BOARD_VOICE.lastId = BOARD_VOICE_PENDING[data.last_note.status]
          ? Math.max(0, data.last_note.note_id - 1)
          : data.last_note.note_id;
        boardVoiceSaveCursor();
      }
    }
    return data;
  } catch (e) {
    $.boardVoiceBadge.className = 'badge err';
    $.boardVoiceBadge.textContent = '不可用';
    if ($.boardVoiceHint) $.boardVoiceHint.textContent = e.message;
    return null;
  }
}

/** 有未终态视觉询问时，语音回答要立刻生效（第 9 周协同）。
 *  说「确认重拍」本来就该等价于点按钮，不该再要求人回网页按发送。 */
async function boardVoiceHasPendingInquiry() {
  try {
    const data = await apiGet('/api/v1/vision/inquiries?active=1&limit=1');
    return !!(data && Number(data.count) > 0);
  } catch (e) {
    return false;   // 查询失败按「没有询问」处理：宁可不自动发，也不误执行
  }
}

/** 处理一条新记录：填入输入框；勾选自动发送且空闲时直接执行 */
function boardVoiceHandleNote(note) {
  boardVoiceRenderNote(note);
  if (note.status === 'ok' && note.text) {
    if ($.voiceInput) $.voiceInput.value = note.text;
    voiceLog('板端识别', note.text, note.request_id);
    boardVoiceSetLine('识别完成：' + note.text);
    const canSend = !VOICE.busy && !VOICE.stopping && !VOICE.listening;
    if ($.boardVoiceAutoSend && $.boardVoiceAutoSend.checked && canSend) {
      voiceSubmit(note.text, { inputSource: '板端麦克风' });
      return;
    }
    if (VOICE.busy) {
      voiceSetStage('板端识别完成', 'ok',
        '识别文字已填入输入框；当前任务还在执行，完成后可手动发送。');
      boardVoiceSetLine('已填入输入框（当前任务执行中，未自动发送）');
    } else {
      voiceSetStage('板端识别完成', 'ok', '识别文字已填入输入框，点击“发送任务”。');
    }
    // 未勾选自动发送时，只在「确实有询问在等人回答」这一种情况下自动提交：
    // 这句语音大概率就是在回答那个提问。没有询问时保持原样，等人确认。
    if (canSend) {
      boardVoiceHasPendingInquiry().then((pending) => {
        if (!pending || VOICE.busy || VOICE.stopping || VOICE.listening) return;
        boardVoiceSetLine('有待回应的视觉询问，已自动提交这句回答');
        voiceSubmit(note.text, { inputSource: '板端麦克风（回答视觉询问）' });
      });
    }
  } else {
    const why = note.error || note.status || 'unknown';
    voiceLog('板端识别异常', note.status + ' · ' + why, note.request_id);
    voiceSetStage('板端识别失败', 'err', '板端语音未能识别：' + why);
    boardVoiceSetLine('识别失败：' + why +
      (note.hint ? '（' + note.hint + '）' : ''));
  }
}

/** 轮询新记录（只取 id > lastId，最多 5 条） */
async function boardVoiceTick() {
  if (BOARD_VOICE.polling || document.hidden) return;
  BOARD_VOICE.polling = true;
  try {
    const data = await apiGet('/api/v1/voice/latest?after_id=' +
      encodeURIComponent(BOARD_VOICE.lastId) + '&limit=5');
    const notes = data.notes || [];
    if (!notes.length) return;
    if (!BOARD_VOICE.primed || !BOARD_VOICE.lastId) {
      // 还没建立游标（首次打开 / 状态接口失败）：只把游标推到最新，不重放历史
      BOARD_VOICE.primed = true;
      BOARD_VOICE.lastId = notes[notes.length - 1].note_id;
      boardVoiceSaveCursor();
      boardVoiceRenderNote(notes[notes.length - 1]);
      return;
    }
    for (const note of notes) {
      if (note.note_id <= BOARD_VOICE.lastId) continue;
      if (BOARD_VOICE_PENDING[note.status]) {
        // 还没轮到本机 worker：只提示一次，游标停在它前面，下一轮再取
        if (!BOARD_VOICE.pendingNotified[note.note_id]) {
          BOARD_VOICE.pendingNotified[note.note_id] = true;
          boardVoiceRenderNote(note);
          voiceLog('板端录音已上传', '等待本机 worker 识别', note.request_id);
          voiceSetStage('等待识别', 'warn',
            '录音已上传到服务端，正在等待本机 worker 识别（约 20 秒内）；' +
            '一直等待请确认电脑上的 run_worker.bat 在运行。');
          boardVoiceSetLine('等待本机 worker 识别…');
        }
        continue;
      }
      if (!BOARD_VOICE.finalized[note.note_id]) {
        BOARD_VOICE.finalized[note.note_id] = true;
        delete BOARD_VOICE.pendingNotified[note.note_id];
        boardVoiceHandleNote(note);
      }
    }
    // 只有游标之后连续都到终态才推进，避免跳过前面还在等待的录音
    let nextId = BOARD_VOICE.lastId;
    while (BOARD_VOICE.finalized[nextId + 1]) {
      nextId += 1;
      delete BOARD_VOICE.finalized[nextId];
    }
    if (nextId > BOARD_VOICE.lastId) {
      BOARD_VOICE.lastId = nextId;
      boardVoiceSaveCursor();
    }
  } catch (e) {
    /* 状态卡片负责报错；轮询本身不弹窗 */
  } finally {
    BOARD_VOICE.polling = false;
  }
}

/** 网页上传一段 WAV 自测（不依赖板子，用来先验证服务端 + 页面链路） */
async function boardVoiceUpload(file) {
  if (!file) return;
  if (VOICE.busy || VOICE.stopping) {
    boardVoiceSetLine('当前任务执行中，稍后再上传。');
    return;
  }
  const device = (state.current && /^[A-Za-z0-9._-]+$/.test(state.current))
    ? state.current : 'web-upload';
  const rid = voiceNewRequestId('voice');
  boardVoiceSetLine('正在上传 ' + file.name + ' …');
  try {
    const res = await fetch('/api/v1/voice?device_id=' + encodeURIComponent(device) +
      '&source=upload&request_id=' + encodeURIComponent(rid), {
      method: 'POST',
      headers: { 'Content-Type': file.type || 'application/octet-stream' },
      body: file,
      cache: 'no-store',
    });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      throw new Error((data && data.error) || ('接口返回 ' + res.status));
    }
    if (data.note) {
      if (BOARD_VOICE_PENDING[data.note.status]) {
        BOARD_VOICE.pendingNotified[data.note.note_id] = true;
        boardVoiceRenderNote(data.note);
        voiceLog('板端录音已上传', '等待本机 worker 识别', data.note.request_id);
        boardVoiceSetLine('上传完成，等待本机 worker 识别（约 20 秒内）…');
      } else {
        boardVoiceHandleNote(data.note);
        if (data.note.note_id > BOARD_VOICE.lastId) {
          BOARD_VOICE.lastId = data.note.note_id;
          boardVoiceSaveCursor();
        }
      }
    }
    if (!data.note || !BOARD_VOICE_PENDING[data.note.status]) {
      boardVoiceSetLine('上传完成：' + (data.status || '') +
        (data.text ? ' → ' + data.text : ' (无文字)'));
    }
  } catch (e) {
    boardVoiceSetLine('上传失败：' + e.message);
  }
}

function initBoardVoice() {
  if (!$.boardVoiceBadge) return;
  if ($.boardVoiceRefresh) {
    $.boardVoiceRefresh.addEventListener('click', () => {
      void refreshBoardVoiceStatus();
    });
  }
  if ($.boardVoiceFile) {
    $.boardVoiceFile.addEventListener('change', () => {
      const file = $.boardVoiceFile.files && $.boardVoiceFile.files[0];
      $.boardVoiceFile.value = '';       // 允许连续选同一个文件
      if (file) void boardVoiceUpload(file);
    });
  }
  void (async () => {
    const data = await refreshBoardVoiceStatus();
    if (data && data.last_note) {
      if (!BOARD_VOICE.lastId || data.last_note.note_id < BOARD_VOICE.lastId) {
        BOARD_VOICE.lastId = BOARD_VOICE_PENDING[data.last_note.status]
          ? Math.max(0, data.last_note.note_id - 1)
          : data.last_note.note_id;
        boardVoiceSaveCursor();
      }
    }
    BOARD_VOICE.primed = true;
    if (BOARD_VOICE.timer) clearInterval(BOARD_VOICE.timer);
    BOARD_VOICE.timer = setInterval(boardVoiceTick, BOARD_VOICE_POLL_MS);
    void boardVoiceTick();
  })();
}

initBoardVoice();

/* ------------------------------------------------------------------ *
 *  离线与补传（第 14 周）
 *
 *  回答三个问题：① 板子现在算在线、离线还是未知，凭什么（故障注入 /
 *  板端自述 / 服务端观测，三种依据不混用，「没有消息」不当作在线）；
 *  ② 断网期间攒了什么、恢复后补传了什么（消息流水带原观测时间 / 接收时间 /
 *  补传延迟 / 实时或补传）；③ 原始数据保留期与控制指令有效期各是多少
 *  （分开列，不混成一个「过期时间」）。
 *  数据来自 /api/v1/sync/status 等下钻接口，不进 800 ms 常驻请求。
 *  渲染一律 createElement + textContent：basis / detail / reason 里有自由文本。
 * ------------------------------------------------------------------ */
const syncState = { device: '', busy: false, policyKey: '' };

function syncVal(v) {
  return (v === null || v === undefined) ? '—（未报）' : String(v);
}

function syncTextLines(box, lines) {
  if (!box) return;
  box.innerHTML = '';
  for (const line of lines) {
    const p = document.createElement('p');
    p.className = 'src-note';
    p.textContent = line;
    box.appendChild(p);
  }
}

function renderSyncCounts(st) {
  const box = el('syncCounts');
  if (!box) return;
  box.innerHTML = '';
  const link = st.link || {};
  const ob = st.outbox || {};
  const inj = st.injection;
  const chips = [
    ['链路', (link.state_cn || '—') + ' · ' + (link.source_cn || '—')],
    ['待发', ob.reported ? syncVal(ob.pending) : '未上报'],
    ['已补传', ob.reported ? syncVal(ob.flushed) : '未上报'],
    ['丢弃', ob.reported ? syncVal(ob.dropped) : '未上报'],
    ['被拒', ob.reported ? syncVal(ob.rejected) : '未上报'],
    ['队列上限', ob.reported ? syncVal(ob.queue_limit) : '未上报'],
    ['占用', ob.reported ? syncVal(ob.bytes_used) : '未上报'],
    ['注入', inj ? (inj.mode_cn || inj.mode) : '无'],
  ];
  for (const [k, v] of chips) {
    const chip = document.createElement('span');
    chip.className = 'src-count';
    const b = document.createElement('b');
    b.textContent = k;
    chip.appendChild(b);
    chip.appendChild(document.createTextNode(' ' + v));
    box.appendChild(chip);
  }
}

function renderSyncNotices(notices) {
  const items = (notices || []).map((n) => ctxItem({
    kind: 'pending',
    itemId: n.mode,
    title: n.label || n.mode,
    chip: '仅展示 · 不拦请求',
    chipCls: 'stale',
    text: n.note || '—',
    meta: 'source=' + (n.source || 'injected') + ' · display_only=' +
          String(!!n.display_only) + ' · affects_gate=' + String(!!n.affects_gate) +
          ' · 生效至 ' + (n.expires_at_str || '—') +
          (n.expires_in_s !== null && n.expires_in_s !== undefined
            ? '（剩 ' + Math.round(n.expires_in_s) + ' s）' : ''),
  }));
  fillCtxList('syncNotices', items, '—（没有仅展示类注入提示）');
}

function renderSyncLink(link) {
  const box = el('syncLink');
  if (!box) return;
  const l = link || {};
  box.dataset.state = l.state || '';
  box.dataset.source = l.source || '';
  const ev = l.last_evidence_at_str
    ? (l.last_evidence_at_str + '（' + (l.last_evidence_table || '—') + '，' +
       (l.last_evidence_age_s !== null && l.last_evidence_age_s !== undefined
         ? l.last_evidence_age_s + ' s 前' : '') + '）')
    : ('窗口 ' + (l.window_s != null ? l.window_s : '—') + ' s 内没有任何证据');
  syncTextLines(box, [
    '判断：' + (l.state_cn || '—') + '（state=' + (l.state || '—') + '） · 依据来源：' +
      (l.source_cn || '—') + '（source=' + (l.source || '—') + '）',
    '凭什么：' + (l.basis || '—'),
    '最近证据：' + ev,
    '判断窗口：' + (l.window_s != null ? l.window_s : '—') + ' s' +
      (l.injected ? ' · 注入模式 ' + (l.injected_mode || '—') : ' · 非注入'),
  ]);
}

function renderSyncOutbox(ob) {
  const box = el('syncOutbox');
  if (!box) return;
  const o = ob || {};
  box.dataset.reported = o.reported ? 'true' : 'false';
  if (!o.reported) {
    syncTextLines(box, ['未上报：' + (o.note || '板端尚未上报同步状态') +
      '（pending 等字段均为 null，不显示为 0）']);
    return;
  }
  const lim = o.queue_limit;
  const used = o.bytes_used;
  const fill = (lim && used !== null && used !== undefined)
    ? '（占上限 ' + Math.round(used / lim * 100) + '%）' : '';
  syncTextLines(box, [
    '报告 #' + (o.report_id != null ? o.report_id : '—') + ' · 事件 ' +
      (o.event_cn || '—') + '（' + (o.event || '—') + '） · 上报于 ' +
      (o.reported_at_str || '—'),
    '待发 pending ' + syncVal(o.pending) + ' / 队列上限 ' + syncVal(o.queue_limit) +
      ' · 已补传 flushed ' + syncVal(o.flushed) + ' · 丢弃 dropped ' +
      syncVal(o.dropped) + ' · 被拒 rejected ' + syncVal(o.rejected),
    '占用字节 ' + syncVal(o.bytes_used) + fill + ' · 最旧 ' + (o.oldest_str || '—') +
      ' · 最新 ' + (o.newest_str || '—'),
    (o.note || '') + (o.detail ? ' · 板端备注：' + o.detail : ''),
  ]);
}

function renderSyncMessages(list) {
  const tb = el('syncMessagesBody');
  const cnt = el('syncMsgCount');
  if (cnt) cnt.textContent = '· ' + list.length + ' 条';
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 7;
    td.textContent = '—（还没有消息：板端上网后上传 / 拍照 / 观测 / 事件 / 语音都会出现在这里）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const m of list) {
    const tr = document.createElement('tr');
    tr.dataset.state = m.state || '';
    tr.dataset.kind = m.kind || '';
    if (m.msg_id) tr.dataset.msgId = m.msg_id;
    const cells = [
      m.received_at_str || '—',
      (m.kind_cn || m.kind || '—') + ' · ' + (m.ref || '—'),
      m.msg_id ? ('msg_id ' + m.msg_id) : (m.request_id ? 'rid ' + m.request_id : '—'),
      (m.origin_at_str || '—') + '（' + (m.time_basis_cn || '—') + '）',
      (m.backfill_s === null || m.backfill_s === undefined)
        ? '—（未对时，不计）'
        : (Number(m.backfill_s).toFixed(1) + ' s' + (m.backfilled ? ' · 超阈值' : '')),
      m.state_cn || '—',
      m.detail || '—',
    ];
    cells.forEach((txt) => {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

function renderSyncPolicy(p) {
  const tb = el('syncPolicyBody');
  if (!tb || !p) return;
  tb.innerHTML = '';
  const add = (cat, item, val, note) => {
    const tr = document.createElement('tr');
    [cat, item, val, note].forEach((txt) => {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  };
  for (const r of (p.raw_retention || [])) {
    add('原始数据保留', r.label || r.kind, r.retention_cn || '—', r.note || '');
  }
  const ctl = p.control_ttl || {};
  const rng = ctl.task_timeout_range_s || [];
  add('控制指令有效期', '采集任务默认超时',
      (ctl.task_default_timeout_s != null ? ctl.task_default_timeout_s + ' s' : '—'),
      '可设范围 ' + (rng.length === 2 ? rng[0] + '–' + rng[1] + ' s' : '—'));
  add('控制指令有效期', '闭环事件默认有效期',
      (ctl.event_default_ttl_s != null ? ctl.event_default_ttl_s + ' s' : '—'),
      ctl.note || '');
  const info = el('syncPolicyInfo');
  if (info) {
    info.textContent = '· 策略版本 ' + p.version + ' · 补传阈值 ' + p.backfill_flag_s +
      ' s · 时钟容差 ' + p.clock_skew_tol_s + ' s · 在线窗口 ' + p.online_window_s + ' s';
  }
  // 注入模式下拉框：固定顺序；只在模式清单变化时重建，避免每轮刷新重置用户的选择
  const sel = el('syncInjectMode');
  const li = p.link_injection || {};
  const cn = li.mode_cn || {};
  const key = Object.keys(cn).join(',');
  if (sel && syncState.policyKey !== key) {
    const prev = sel.value;
    sel.innerHTML = '';
    for (const mode of SYNC_INJECT_MODE_ORDER) {
      if (!(mode in cn)) continue;
      const op = document.createElement('option');
      op.value = mode;
      const gate = (li.gate_modes || []).indexOf(mode) >= 0;
      op.textContent = (cn[mode] || mode) + (gate ? ' [真闸门]' : ' [仅展示]');
      sel.appendChild(op);
    }
    if (prev) sel.value = prev;
    syncState.policyKey = key;
  }
  const note = el('syncInjectNote');
  if (note) {
    note.textContent = (li.note || '') + ' 默认 ' + li.default_duration_s +
      ' s，最长 ' + li.max_duration_s + ' s。';
  }
}

function renderSyncInjections(list) {
  const tb = el('syncInjectionsBody');
  if (!tb) return;
  tb.innerHTML = '';
  if (!list.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 8;
    td.textContent = '—（还没有注入记录）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const x of list) {
    const tr = document.createElement('tr');
    tr.dataset.mode = x.mode || '';
    tr.dataset.active = x.active ? 'true' : 'false';
    let statusTxt;
    if (x.active) {
      statusTxt = '生效中' + (x.expires_in_s !== null && x.expires_in_s !== undefined
        ? '（剩 ' + Math.round(x.expires_in_s) + ' s）' : '');
    } else if (x.clear_reason) {
      statusTxt = '已结束（' + (SYNC_CLEAR_REASON_CN[x.clear_reason] || x.clear_reason) + '）';
    } else {
      statusTxt = '已到期';
    }
    const cells = [
      '#' + x.id,
      x.mode_cn || x.mode || '—',
      x.kind_cn || '—',
      x.created_at_str || '—',
      x.expires_at_str || '—',
      statusTxt,
      x.reason || '—',
      x.created_by || '—',
    ];
    cells.forEach((txt) => {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

function renderSync(st) {
  const link = st.link || {};
  const badge = el('syncBadge');
  if (badge) {
    if (link.state === 'offline') {
      badge.className = 'badge err';
      badge.textContent = (link.state_cn || '离线') + ' · ' + (link.source_cn || '—');
    } else if (link.state === 'online') {
      badge.className = 'badge ok';
      badge.textContent = (link.state_cn || '在线') + ' · ' + (link.source_cn || '—');
    } else {
      badge.className = 'badge off';
      badge.textContent = '未知 · ' + (link.source_cn || '无依据');
    }
  }
  const info = el('syncInfo');
  if (info) {
    info.textContent = '· 设备 ' + (st.device_id || '—') + ' · 生成于 ' +
      (st.generated_at_str || '—') + ' · 策略 ' +
      ((st.policy && st.policy.version) || '—');
  }
  renderSyncCounts(st);
  renderSyncNotices(st.notices || []);
  renderSyncLink(link);
  renderSyncOutbox(st.outbox);
  renderSyncMessages(st.messages || []);
  renderSyncPolicy(st.policy);

  const inj = st.injection;
  const ib = el('syncInjectBadge');
  if (ib) {
    if (!inj) {
      ib.className = 'badge off';
      ib.textContent = '无注入';
    } else if (inj.affects_gate) {
      ib.className = 'badge warn';
      ib.textContent = '真闸门注入中：' + (inj.mode_cn || inj.mode);
    } else {
      ib.className = 'badge warn';
      ib.textContent = '仅展示注入中：' + (inj.mode_cn || inj.mode);
    }
  }
  const box = el('syncInjection');
  if (box) {
    if (!inj) {
      box.dataset.mode = '';
      syncTextLines(box, ['当前没有生效中的注入（链路判断不受注入影响）。']);
    } else {
      box.dataset.mode = inj.mode || '';
      syncTextLines(box, [
        '生效中：' + (inj.mode_cn || inj.mode) + '（' + inj.mode + '） · ' +
          (inj.kind_cn || '—') + ' · affects_gate=' + String(!!inj.affects_gate) +
          ' · display_only=' + String(!!inj.display_only),
        '生效于 ' + (inj.created_at_str || '—') + ' · 到期 ' +
          (inj.expires_at_str || '—') +
          (inj.expires_in_s !== null && inj.expires_in_s !== undefined
            ? '（剩 ' + Math.round(inj.expires_in_s) + ' s）' : '') +
          ' · 操作人 ' + (inj.created_by || '—') +
          (inj.reason ? ' · 原因：' + inj.reason : ''),
        inj.note || '',
      ]);
    }
  }
  renderSyncInjections(st.injections || []);
}

async function refreshSync() {
  const badge = el('syncBadge');
  const info = el('syncInfo');
  if (!state.current) {
    syncState.device = '';
    if (badge) { badge.className = 'badge off'; badge.textContent = '未选择设备'; }
    if (info) info.textContent = '';
    return;
  }
  if (syncState.busy) return;
  syncState.busy = true;
  try {
    const st = await apiGet('/api/v1/sync/status?device_id=' +
      encodeURIComponent(state.current) + '&limit=' + SYNC_MSG_LIMIT);
    syncState.device = state.current;
    renderSync(st);
  } catch (e) {
    if (badge) { badge.className = 'badge err'; badge.textContent = '不可用'; }
    if (info) info.textContent = '· 同步状态查询失败：' + e.message;
  } finally {
    syncState.busy = false;
  }
}

function setSyncInjectMsg(text) {
  const m = el('syncInjectMsg');
  if (m) m.textContent = text;
}

async function syncInjectSubmit() {
  if (!state.current) { setSyncInjectMsg('请先选择设备'); return; }
  const sel = el('syncInjectMode');
  const mode = sel ? sel.value : '';
  const durEl = el('syncInjectDur');
  const dur = durEl ? Number(durEl.value) : 120;
  const reasonEl = el('syncInjectReason');
  const body = { device_id: state.current, mode: mode, duration_s: dur };
  if (reasonEl && reasonEl.value.trim()) body.reason = reasonEl.value.trim();
  try {
    const res = await apiPost('/api/v1/sync/inject', body);
    const inj = res.injection || {};
    setSyncInjectMsg('已登记注入 ' + (inj.mode_cn || mode) + '：' +
      (inj.kind_cn || '—') + '，到期 ' + (inj.expires_at_str || '—'));
    renderStatus('已登记故障注入：' + (inj.mode_cn || mode), 'info');
    await refreshSync();
  } catch (e) {
    setSyncInjectMsg('注入失败：' + e.message);
    renderStatus('⚠ 注入失败：' + e.message, 'error');
  }
}

async function syncInjectClear() {
  if (!state.current) return;
  try {
    const res = await apiDelete('/api/v1/sync/inject/' +
      encodeURIComponent(state.current));
    setSyncInjectMsg(res.cleared
      ? ('已清除 ' + res.cleared + ' 条生效中的注入')
      : '当前没有生效中的注入');
    await refreshSync();
  } catch (e) {
    setSyncInjectMsg('清除失败：' + e.message);
  }
}

function syncTraceSummary(m) {
  const t = m._table;
  const v = (x) => (x === null || x === undefined || x === '' ? '—' : String(x));
  if (t === 'uploads') {
    return '批次 #' + m.id + ' · ' + v(m.source) + ' × ' + v(m.sample_count) + ' 点' +
      (m.request_id ? ' · 任务 ' + m.request_id : '') + ' · ' + v(m.trigger);
  }
  if (t === 'photos') {
    return '照片 #' + m.id + ' · ' + v(m.bytes) + ' B' +
      (m.request_id ? ' · 任务 ' + m.request_id : '') + ' · ' + v(m.origin);
  }
  if (t === 'observations') {
    return '观测 #' + m.id + ' · ' + v(m.source) + ' · ' +
      v(m.outcome || (m.ok ? 'ok' : 'fail')) + ' · ' + v(m.detail);
  }
  if (t === 'events') {
    return '事件 ' + v(m.request_id) + ' · ' + v(m.kind) + ' · ' + v(m.status);
  }
  if (t === 'voice_notes') {
    return '语音 #' + m.id + ' · ' + v(m.status) + ' · ' + v(m.duration_ms) + ' ms';
  }
  if (t === 'tasks') {
    return '任务 ' + v(m.request_id) + ' · ' + v(m.kind) + ' · ' + v(m.status) +
      (m.upload_id != null ? ' · 批次 #' + m.upload_id : '');
  }
  if (t === 'sync_reports') {
    return '同步报告 #' + m.id + ' · ' + v(m.event) +
      (m.link_state ? ' · ' + m.link_state : '') + ' · pending ' + v(m.pending);
  }
  if (t === 'vision_results') {
    return '视觉结果（照片 #' + v(m.photo_id) + '） · ' + v(m.label) + ' · ' +
      v(m.decision) + ' · ' + v(m.model_version);
  }
  return Object.keys(m).filter((k) => k !== '_table').slice(0, 4).join(' ');
}

function renderSyncTrace(matches, q, count) {
  const tb = el('syncTraceBody');
  const msg = el('syncTraceMsg');
  if (msg) msg.textContent = '命中 ' + count + ' 条（q=' + q + '）';
  if (!tb) return;
  tb.innerHTML = '';
  if (!matches.length) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.textContent = '—（没有表命中 ' + q + '：确认 msg_id / request_id / 行号是否完整）';
    tr.appendChild(td);
    tb.appendChild(tr);
    return;
  }
  for (const m of matches) {
    const tr = document.createElement('tr');
    tr.dataset.table = m._table || '';
    const recvStr = m.received_at_str || m.created_at_str || '—';
    const devStr = m.ts_ms_str || m.device_ts_ms_str || '—';
    const ident = m.msg_id
      ? ('msg_id ' + m.msg_id + (m.request_id ? ' / rid ' + m.request_id : ''))
      : (m.request_id ? ('rid ' + m.request_id) : '—');
    const cells = [
      m._table || '—',
      (m.id != null ? ('#' + m.id) : (m.photo_id != null ? ('#' + m.photo_id) : '—')),
      ident,
      devStr,
      recvStr,
      syncTraceSummary(m),
    ];
    cells.forEach((txt) => {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.appendChild(td);
    });
    tb.appendChild(tr);
  }
}

async function syncTraceSearch() {
  const inp = el('syncTraceInput');
  const msg = el('syncTraceMsg');
  const q = inp ? inp.value.trim() : '';
  if (!q) {
    if (msg) msg.textContent = '请输入 msg_id / request_id / 行号';
    return;
  }
  try {
    const res = await apiGet('/api/v1/trace?q=' + encodeURIComponent(q));
    renderSyncTrace(res.matches || [], res.q || q, res.count || 0);
  } catch (e) {
    if (msg) msg.textContent = '追溯失败：' + e.message;
  }
}

if (el('syncInjectBtn')) {
  el('syncInjectBtn').addEventListener('click', () => { void syncInjectSubmit(); });
}
if (el('syncInjectClearBtn')) {
  el('syncInjectClearBtn').addEventListener('click', () => { void syncInjectClear(); });
}
if (el('syncTraceBtn')) {
  el('syncTraceBtn').addEventListener('click', () => { void syncTraceSearch(); });
}
if (el('syncTraceInput')) {
  el('syncTraceInput').addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      ev.preventDefault();
      void syncTraceSearch();
    }
  });
}

/* ------------------------------------------------------------------ *
 *  功能分区（同一页面内切换，避免十几张卡片竖着堆成一长条）
 *
 *  12 个分区按钮 ↔ 12 个 .tab-panel：按钮 data-tab="x" 对应面板 id="panel-x"。
 *  所有卡片/控件的元素 id 都没改，隐藏只是给面板加/去 .active；DOM 一直在，
 *  所以 800 ms 主轮询照常把数据写进"看不见"的卡片，切过去看到的就是最新的。
 *
 *  两个必须注意的点：
 *   1) canvas 在 display:none 的父节点里 clientWidth = 0，fitCanvas 会退回 900px
 *      兜底宽度 —— 所以切回「实时数据」时要按真实尺寸重画一次（refreshTab 做）。
 *   2) 顶层 const/let（LIVE / SCENE / TABS 等）在脚本求值阶段处于 TDZ，本模块的
 *      同步代码只碰 DOM；所有刷新调用都发生在初始化之后或事件回调里。
 * ------------------------------------------------------------------ */

const TABS = ['data', 'history', 'voice', 'task', 'control', 'camera', 'vision', 'event',
              'sources', 'context', 'reminders', 'sync'];
const TAB_KEY = 'imu_web_tab';    // localStorage：记住上次停留的分区，下次打开还停在那页
let activeTab = 'data';

/** 切换分区。opts.silent 不写 hash；opts.noRefresh 不补刷数据（首屏用，避免重复打接口） */
function switchTab(id, opts) {
  opts = opts || {};
  if (TABS.indexOf(id) < 0) id = 'data';
  activeTab = id;

  TABS.forEach((t) => {
    const panel = el('panel-' + t);
    if (panel) panel.classList.toggle('active', t === id);
    const btn = el('tab-' + t);
    if (btn) {
      btn.setAttribute('aria-selected', t === id ? 'true' : 'false');
      btn.tabIndex = (t === id) ? 0 : -1;     // 只有当前分区留在 Tab 键序列里
    }
  });

  if (!opts.silent) {
    try { window.location.hash = 'tab=' + id; } catch (e) { /* 某些环境忽略 */ }
  }
  try { window.localStorage.setItem(TAB_KEY, id); } catch (e) { /* 隐私模式忽略 */ }
  if (!opts.noRefresh) refreshTab(id);
}

/** 切过去时补刷一次：数据不用等下一轮 800 ms 轮询；canvas 按真实尺寸重画 */
function refreshTab(id) {
  if (id === 'data') {
    drawChart(state.lastPoints || []);
    drawScene3D(state.lastPoints || []);
  } else if (id === 'history') {
    refreshHistory();          // 采集历史列表（新批次 / 换设备 / 换过滤条件）
  } else if (id === 'voice') {
    void refreshAgentStatus();
    void refreshMicPermission();
    void refreshBoardVoiceStatus();   // 板端识别引擎状态（vosk/模型是否就绪）
    voiceRefreshButtons();     // 输入框、录音、停止按钮按当前状态重新启用
  } else if (id === 'task') {
    refreshLatestTask();       // 任务卡片 + 任务历史表（同一次 /api/v1/tasks 请求）
  } else if (id === 'control') {
    refreshControl();          // device_control 真相源
    renderCompare();           // 手动批次 vs 周期批次
  } else if (id === 'camera') {
    refreshLive();             // 直播最新一帧
    refreshGallery();          // 照片画廊
    refreshPhotoTimer();       // 定时轮拍配置与进度
    refreshCaptureAuth();      // 权限模式/请求人
    refreshCaptureAudit();     // 采集权限审计表
  } else if (id === 'vision') {
    refreshVision();           // 推理结果 + 四类样例 + 汇总
  } else if (id === 'event') {
    refreshEvents(true);       // 闭环事件卡片 + 流水表
  } else if (id === 'sources') {
    refreshSources();          // 七源五态 + 板端观测流水（第 10 周）
  } else if (id === 'context') {
    refreshContext();          // 三层对照 + 已知事实 / 待确认 / 冲突（第 11 周）
  } else if (id === 'reminders') {
    refreshReminders({ syncForm: true });   // 偏好 / 反馈 / 版本 / 前后对照（第 12 周）
  } else if (id === 'sync') {
    refreshSync();             // 链路依据 / 队列水位 / 消息流水 / 策略 / 注入（第 14 周）
  }
}

/** #tab=camera 这类深链（也便于自动化自检直达某个分区；只认已知分区名） */
function tabFromHash() {
  try {
    const m = /(?:^#|&)tab=([a-z]+)/.exec(window.location.hash || '');
    if (m && TABS.indexOf(m[1]) >= 0) return m[1];
  } catch (e) { /* 忽略 */ }
  return '';
}

// 分区条：点击切换；左右方向键在分区之间移动（WAI-ARIA tabs 的惯例操作）
document.querySelectorAll('#tabNav .tab').forEach((btn) => {
  btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  btn.addEventListener('keydown', (ev) => {
    const step = ev.key === 'ArrowRight' ? 1 : (ev.key === 'ArrowLeft' ? -1 : 0);
    if (!step) return;
    ev.preventDefault();
    const next = TABS[(TABS.indexOf(btn.dataset.tab) + step + TABS.length) % TABS.length];
    switchTab(next);
    const nextBtn = el('tab-' + next);
    if (nextBtn) nextBtn.focus();
  });
});

// 浏览器前进 / 后退（只变 hash，不会重新加载页面）
window.addEventListener('hashchange', () => {
  const t = tabFromHash();
  if (t && t !== activeTab) switchTab(t);
});

/** ?upload=<批号>：直达某一批历史数据的详情（可分享的链接，也便于自动化自检） */
function uploadFromQuery() {
  try {
    const v = new URLSearchParams(window.location.search).get('upload') || '';
    return /^\d+$/.test(v) ? v : '';
  } catch (e) {
    return '';
  }
}

// 首屏分区优先级：URL hash（#tab=camera）> ?upload=（历史详情）> 上次停留的分区 > 默认「实时数据」。
// noRefresh：首屏数据由下面的 poll() / refreshSidePanels() 统一拉取，别重复打接口。
(function initTabs() {
  const autoUpload = uploadFromQuery();
  let t = tabFromHash();
  if (!t && autoUpload) t = 'history';
  if (!t) {
    try {
      const saved = window.localStorage.getItem(TAB_KEY);
      if (saved && TABS.indexOf(saved) >= 0) t = saved;
    } catch (e) { /* 忽略 */ }
  }
  switchTab(t || 'data', { silent: true, noRefresh: true });
  refreshCaptureAuth();   // 首屏就显示 open/token 模式，避免用户以为按钮有权限
  // 等首屏设备列表落地再打开详情（列表要按设备过滤，晚了才不会先闪一次「全部设备」）
  if (autoUpload) setTimeout(() => openUploadDetail(autoUpload), 800);
})();
