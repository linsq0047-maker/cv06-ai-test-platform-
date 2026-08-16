const state = {
  input: [],
  lastResult: null,
  resultTab: "tools",
  resource: "prompt",
  sessionId: null,
  mockState: {
    globalStatus: "online",
    cookingStage: 0,
    setParams: [],
    probeStatus: "connected",
    ovenLight: false,
    volume: 50,
    systemSound: true,
    conversationIdleSecond: 30
  }
};

const $ = id => document.getElementById(id);
const pretty = value => JSON.stringify(value, null, 2);

async function request(url, options = {}) {
  const response = await fetch(url, {headers: {"Content-Type": "application/json"}, ...options});
  const body = await response.json();
  if (!response.ok || body.error) throw new Error(body.error || `HTTP ${response.status}`);
  return body;
}

function toast(message, error = false) {
  const node = $("toast");
  node.textContent = message;
  node.style.background = error ? "#b42318" : "#101828";
  node.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => node.classList.add("hidden"), 3500);
}

function setBusy(busy) {
  $("send").disabled = busy;
  $("status").textContent = busy ? "模型运行中…" : "就绪";
}

function addMessage(role, text, tools = []) {
  const item = document.createElement("div");
  item.className = `message ${role}`;
  const roleName = role === "user" ? "用户" : "CV06 AI";
  item.innerHTML = `<div class="role">${roleName}</div><div class="bubble"></div>`;
  item.querySelector(".bubble").textContent = text || "（模型仅返回了工具调用，暂无文本回复）";
  tools.forEach(tool => {
    const badge = document.createElement("span");
    badge.className = "tool-badge";
    badge.textContent = tool.name;
    item.querySelector(".bubble").appendChild(document.createElement("br"));
    item.querySelector(".bubble").appendChild(badge);
  });
  $("messages").appendChild(item);
  $("messages").scrollTop = $("messages").scrollHeight;
}

function refreshResult() {
  if (!state.lastResult) return;
  if (state.lastResult.comparison) {
    const {baseline, current} = state.lastResult.comparison;
    const content = state.resultTab === "tools" ? {
      baseline: baseline.toolCalls,
      current: current.toolCalls
    } : state.resultTab === "raw" ? {
      baseline: {reply: baseline.outputText, output: baseline.output, usage: baseline.usage},
      current: {reply: current.outputText, output: current.output, usage: current.usage}
    } : {
      baseline: baseline.requestLog,
      current: current.requestLog
    };
    $("resultView").textContent = pretty(content);
    return;
  }
  const content = state.resultTab === "tools" ? state.lastResult.toolCalls
    : state.resultTab === "raw" ? state.lastResult.output
    : state.lastResult.requestLog;
  $("resultView").textContent = pretty(content);
}

async function loadConfig() {
  const data = await request("/api/config");
  if (Array.isArray(data.settings.models)) {
    $("model").replaceChildren(...data.settings.models.map(model => {
      const option = document.createElement("option");
      option.value = model;
      option.textContent = model;
      return option;
    }));
  }
  $("model").value = data.settings.model;
  $("reasoningEffort").value = data.settings.reasoningEffort || "low";
  $("apiBase").value = data.settings.apiBase;
  $("temperatureUnit").value = data.settings.temperatureUnit;
  $("apiKey").placeholder = data.hasEnvironmentApiKey
    ? "已检测到环境变量 OPENAI_API_KEY"
    : "输入 OpenAI API Key（仅保留在页面内存）";
}

async function loadResource(baseline = false) {
  if (state.resource === "mock") {
    $("resourceEditor").value = pretty(state.mockState);
    $("resourceHint").textContent = "本会话模拟设备状态";
    return;
  }
  const unit = $("temperatureUnit").value;
  const data = await request(`/api/resource?kind=${state.resource}&unit=${unit}&baseline=${baseline}`);
  const text = typeof data.value === "string" ? data.value : pretty(data.value);
  if (baseline) {
    $("baselineView").textContent = text;
    $("baselineBox").classList.remove("hidden");
  } else {
    $("resourceEditor").value = text;
    $("resourceHint").textContent = `当前工作版本 · ${state.resource} ${unit}`;
  }
}

async function saveResource() {
  if (state.resource === "mock") {
    state.mockState = JSON.parse($("resourceEditor").value);
    toast("模拟设备状态已应用到当前会话");
    return;
  }
  let value = $("resourceEditor").value;
  if (state.resource !== "prompt") value = JSON.parse(value);
  await request(`/api/resource?kind=${state.resource}&unit=${$("temperatureUnit").value}`, {
    method: "PUT", body: JSON.stringify({value})
  });
  toast("当前工作版本已保存，可立即重新测试");
}

async function sendMessage() {
  const text = $("userInput").value.trim();
  if (!text) return;
  addMessage("user", text);
  $("userInput").value = "";
  state.input.push({role: "user", content: text});
  setBusy(true);
  try {
    const result = await request("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        sessionId: state.sessionId,
        apiKey: $("apiKey").value,
        apiBase: $("apiBase").value,
        model: $("model").value,
        reasoningEffort: $("reasoningEffort").value,
        temperatureUnit: $("temperatureUnit").value,
        autoExecuteTools: $("autoExecute").checked,
        input: state.input,
        mockState: state.mockState
      })
    });
    state.sessionId = result.sessionId;
    state.input = result.input;
    state.mockState = result.mockState;
    state.lastResult = result;
    addMessage("assistant", result.outputText, result.toolCalls);
    refreshResult();
    toast(`完成：${result.toolCalls.length} 次 Tool Calling`);
  } catch (error) {
    addMessage("assistant", `请求失败：${error.message}`);
    toast(error.message, true);
  } finally {
    setBusy(false);
  }
}

async function compareMessage() {
  const text = $("userInput").value.trim();
  if (!text) return;
  addMessage("user", text);
  $("userInput").value = "";
  const originalInput = structuredClone(state.input);
  const comparisonInput = [...originalInput, {role: "user", content: text}];
  setBusy(true);
  $("compare").disabled = true;
  try {
    const common = {
      apiKey: $("apiKey").value,
      apiBase: $("apiBase").value,
      model: $("model").value,
      reasoningEffort: $("reasoningEffort").value,
      temperatureUnit: $("temperatureUnit").value,
      autoExecuteTools: $("autoExecute").checked,
      input: comparisonInput,
      mockState: state.mockState
    };
    const baseline = await request("/api/chat", {method: "POST", body: JSON.stringify({...common, baseline: true})});
    const current = await request("/api/chat", {method: "POST", body: JSON.stringify({...common, baseline: false})});
    state.sessionId = current.sessionId;
    state.input = current.input;
    state.mockState = current.mockState;
    state.lastResult = {comparison: {baseline, current}};
    addMessage("assistant", `【基线版】\n${baseline.outputText || "（无文本）"}\n\n【当前版】\n${current.outputText || "（无文本）"}`, [
      ...baseline.toolCalls.map(x => ({name: `基线:${x.name}`})),
      ...current.toolCalls.map(x => ({name: `当前:${x.name}`}))
    ]);
    refreshResult();
    toast(`A/B 完成：基线 ${baseline.toolCalls.length} 次，当前 ${current.toolCalls.length} 次 Tool Calling`);
  } catch (error) {
    addMessage("assistant", `A/B 请求失败：${error.message}`);
    toast(error.message, true);
  } finally {
    setBusy(false);
    $("compare").disabled = false;
  }
}

function newSession() {
  state.input = [];
  state.lastResult = null;
  state.sessionId = null;
  $("messages").innerHTML = "";
  $("resultView").textContent = "发送消息后，这里会显示 Tool Calling 名称、参数、模拟结果和完整模型输出。";
  toast("已新建空白会话");
}

function exportSession() {
  if (!state.lastResult) return toast("当前没有可导出的运行结果", true);
  const blob = new Blob([pretty(state.lastResult)], {type: "application/json"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `cv06-session-${state.sessionId || Date.now()}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

document.querySelectorAll("[data-result-tab]").forEach(button => button.addEventListener("click", () => {
  document.querySelectorAll("[data-result-tab]").forEach(x => x.classList.remove("active"));
  button.classList.add("active");
  state.resultTab = button.dataset.resultTab;
  refreshResult();
}));

document.querySelectorAll("[data-resource]").forEach(button => button.addEventListener("click", async () => {
  document.querySelectorAll("[data-resource]").forEach(x => x.classList.remove("active"));
  button.classList.add("active");
  state.resource = button.dataset.resource;
  await loadResource();
}));

$("send").addEventListener("click", sendMessage);
$("compare").addEventListener("click", compareMessage);
$("userInput").addEventListener("keydown", event => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) sendMessage();
});
$("newSession").addEventListener("click", newSession);
$("exportSession").addEventListener("click", exportSession);
$("reloadResource").addEventListener("click", () => loadResource().catch(e => toast(e.message, true)));
$("saveResource").addEventListener("click", () => saveResource().catch(e => toast(e.message, true)));
$("temperatureUnit").addEventListener("change", () => loadResource().catch(e => toast(e.message, true)));
$("showBaseline").addEventListener("click", () => loadResource(true).catch(e => toast(e.message, true)));
$("closeBaseline").addEventListener("click", () => $("baselineBox").classList.add("hidden"));
$("snapshot").addEventListener("click", async () => {
  const name = prompt("快照名称", `experiment-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}`);
  if (!name) return;
  try { await request("/api/snapshots", {method: "POST", body: JSON.stringify({name})}); toast("实验快照已保存"); }
  catch (e) { toast(e.message, true); }
});
$("restoreBaseline").addEventListener("click", async () => {
  if (!confirm("确认将 Prompt、参数表和 Tool schemas 全部恢复为压缩包中的基线版本？")) return;
  try { await request("/api/restore-baseline", {method: "POST", body: "{}"}); await loadResource(); toast("已恢复基线版本"); }
  catch (e) { toast(e.message, true); }
});

Promise.all([loadConfig(), loadResource()]).then(() => {
  $("status").textContent = "就绪";
  addMessage("assistant", "平台已就绪。输入一段 CV06 用户话术开始测试；Ctrl+Enter 可快速发送。你可以随时在右侧修改 Prompt、烹饪参数表或 Tool schema，保存后直接重复同一问题。\n\n提示：真实设备、IOT、语音、FAQ 向量库和 App 写入均被本地模拟。", []);
}).catch(error => toast(error.message, true));
