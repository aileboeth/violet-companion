/**
 * View 6: Models & Tools — API Endpoint / Key / Model Roles, On-Demand Web Search & SearXNG,
 * Android Phone MCP Relay Pairing, Custom MCP Servers (Fluid Morph Add), & Permissions.
 */

import { get, post, put } from "../core/api.js";
import { badge, clear, el, emptyState } from "../core/dom.js";
import { tr } from "../core/i18n.js";
import { setViewHeader, toast } from "../core/store.js";
import { applyCascade } from "../motion/cascade.js";
import { openFluidMorphModal } from "../motion/morph.js";
import { attachTiltCards } from "../motion/tilt.js";

export async function renderModels(root) {
  setViewHeader("模型与工具");
  clear(root);

  let setData = null;
  let toolsData = null;
  let phoneData = null;
  let webData = null;

  try {
    [setData, toolsData, phoneData, webData] = await Promise.all([
      get("/api/control/settings").catch(() => null),
      get("/api/control/tools").catch(() => null),
      get("/api/control/phone-mcp").catch(() => null),
      get("/api/web/status").catch(() => null),
    ]);
  } catch (err) {
    root.appendChild(emptyState(err.message));
    return;
  }

  const byKey = {};
  for (const s of (setData && setData.settings) || []) {
    byKey[s.key] = s;
  }

  // 1. Model Service & Role Config Card
  root.appendChild(buildModelServiceCard(byKey, () => renderModels(root)));

  // 2. Web Search (On-Demand) + Android Phone MCP Relay (2-col)
  root.appendChild(
    el(
      "section",
      { className: "v-grid v-grid-2" },
      buildWebSearchCard(byKey, webData, () => renderModels(root)),
      buildPhoneMcpCard(byKey, phoneData, () => renderModels(root)),
    ),
  );

  // 3. MCP Tool Servers
  root.appendChild(buildMcpServersCard(toolsData, () => renderModels(root)));

  attachTiltCards(root);
  applyCascade(root, { selector: ".v-card, .v-item", stepMs: 32 });
}

function buildModelServiceCard(byKey, reload) {
  const urlIn = el("input", { className: "v-input", value: (byKey.LLM_API_URL && byKey.LLM_API_URL.value) || "", placeholder: "https://api.example.com/v1" });
  const keyIn = el("input", { className: "v-input", type: "password", placeholder: byKey.LLM_API_KEY && byKey.LLM_API_KEY.is_set ? tr("已设置（留空保持不变）") : tr("输入 API Key") });
  const chatIn = el("input", { className: "v-input", value: (byKey.CHAT_LLM_MODEL && byKey.CHAT_LLM_MODEL.value) || "", placeholder: "gpt-5 / deepseek-chat / gemini-2.5-pro" });
  const memIn = el("input", { className: "v-input", value: (byKey.MEMORY_LLM_MODEL && byKey.MEMORY_LLM_MODEL.value) || "", placeholder: tr("记忆整理模型") });
  const decIn = el("input", { className: "v-input", value: (byKey.VIOLET_DECISION_MODEL && byKey.VIOLET_DECISION_MODEL.value) || "", placeholder: tr("留空则复用记忆模型") });
  const visIn = el("input", { className: "v-input", value: (byKey.VISION_LLM_MODEL && byKey.VISION_LLM_MODEL.value) || "", placeholder: tr("留空则复用 Chat 模型") });

  const modelListDatalist = el("datalist", { id: "v-remote-models" });
  chatIn.setAttribute("list", "v-remote-models");
  memIn.setAttribute("list", "v-remote-models");
  decIn.setAttribute("list", "v-remote-models");
  visIn.setAttribute("list", "v-remote-models");

  const saveBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        const changes = {
          LLM_API_URL: urlIn.value.trim(),
          CHAT_LLM_MODEL: chatIn.value.trim(),
          MEMORY_LLM_MODEL: memIn.value.trim(),
          VIOLET_DECISION_MODEL: decIn.value.trim(),
          VISION_LLM_MODEL: visIn.value.trim(),
        };
        if (keyIn.value.trim()) {
          changes.LLM_API_KEY = keyIn.value.trim();
        }
        saveBtn.disabled = true;
        try {
          await put("/api/control/settings", { changes, reason: "model-card" });
          toast(tr("模型服务配置已保存并立即生效"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        } finally {
          saveBtn.disabled = false;
        }
      },
    },
    tr("保存模型配置"),
  );

  const fetchBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        fetchBtn.disabled = true;
        try {
          const res = await post("/api/control/setup/models", {});
          const models = (res && res.models) || [];
          clear(modelListDatalist);
          for (const m of models) {
            modelListDatalist.appendChild(el("option", { value: m }));
          }
          toast(tr("已拉取 {0} 个可用模型", models.length), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          fetchBtn.disabled = false;
        }
      },
    },
    tr("拉取模型列表"),
  );

  const testBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        testBtn.disabled = true;
        try {
          const res = await post("/api/control/setup/test-model", { model: chatIn.value.trim() || undefined });
          toast(tr("连通性测试成功（{0} ms）", res.latency_ms || 0), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          testBtn.disabled = false;
        }
      },
    },
    tr("测试连通"),
  );

  return el(
    "section",
    { className: "v-card v-card-featured", dataset: { tilt: "1" } },
    modelListDatalist,
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h2", { className: "v-card-title", style: { fontSize: "17px" } }, tr("模型服务与角色分配")), el("p", { className: "v-card-sub" }, tr("API Key 仅加密保存、永不回显；支持自动缓存路由"))),
      el("div", { className: "v-row" }, fetchBtn, testBtn, saveBtn),
    ),
    el(
      "div",
      { className: "v-grid v-grid-2" },
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("API 地址")), urlIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("API Key")), keyIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("Chat 主聊天模型")), chatIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("Memory 记忆模型")), memIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("故事大纲 / 前置决断模型")), decIn),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("识图 / 表情包理解模型")), visIn),
    ),
  );
}

function buildWebSearchCard(byKey, webData, reload) {
  const enabled = Boolean(byKey.VIOLET_WEB_ENABLED && byKey.VIOLET_WEB_ENABLED.value);
  const provider = (byKey.VIOLET_WEB_SEARCH_PROVIDER && byKey.VIOLET_WEB_SEARCH_PROVIDER.value) || "searxng";
  const qIn = el("input", { className: "v-input", placeholder: tr("输入关键词测试按需搜索…") });

  const testSearch = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-soft v-btn-sm",
      onClick: async () => {
        if (!qIn.value.trim()) return;
        testSearch.disabled = true;
        try {
          const res = await post("/api/control/tools/web/test", { query: qIn.value.trim() });
          toast(tr("搜索返回 {0} 条结果", (res.results || []).length), "ok");
        } catch (err) {
          toast(err.message, "err");
        } finally {
          testSearch.disabled = false;
        }
      },
    },
    tr("测试搜索"),
  );

  const toggleBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        await put("/api/control/settings", { changes: { VIOLET_WEB_ENABLED: !enabled } });
        toast(!enabled ? tr("已启用按需联网搜索") : tr("已关闭联网搜索"), "ok");
        reload();
      },
    },
    enabled ? tr("关闭联网") : tr("开启联网"),
  );

  return el(
    "div",
    { className: "v-card", dataset: { tilt: "1" } },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("按需联网搜索")), el("p", { className: "v-card-sub" }, tr("仅在需要查资料时按需触发（已移除后台漫游探索）"))),
      badge(enabled ? provider : tr("未开启"), enabled ? "ok" : ""),
    ),
    el(
      "div",
      { className: "v-card-body" },
      webData && webData.today ? el("div", { className: "v-help" }, tr("今日搜索 {0} 次 · 抓取网页 {1} 次", webData.today.searches || 0, webData.today.fetches || 0)) : null,
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("即时搜索测试")), qIn),
      el("div", { className: "v-card-foot" }, testSearch, toggleBtn),
    ),
  );
}

function buildPhoneMcpCard(byKey, phoneData, reload) {
  const p = phoneData || {};
  const relay = p.relay || {};
  const health = p.health || {};
  const server = p.server || {};
  const sensing = p.sensing || {};
  const installed = Boolean(p.installed);
  const deviceConnected = Boolean(health.device_connected || p.connected || server.connected);
  const relayReachable = Boolean(health.reachable);
  const toolCount = Number(server.tools || 0);
  const serverReady = Boolean(server.enabled !== false && (toolCount > 0 || server.status === "ok" || server.status === "connected" || server.token_set));

  let statusText = tr("未连接");
  let statusTone = "";
  if (deviceConnected) {
    statusText = toolCount > 0 ? tr("手机已在线 · {0} 工具", toolCount) : tr("手机已在线");
    statusTone = "ok";
  } else if (installed && relayReachable) {
    statusText = serverReady ? tr("中继在线 · 等待手机") : tr("中继就绪 · 待配对");
    statusTone = "warn";
  } else if (serverReady) {
    statusText = toolCount > 0 ? tr("已接入 · {0} 工具", toolCount) : tr("已配置");
    statusTone = "ok";
  }

  const relayInfo = [];
  if (relay.device_url) {
    relayInfo.push(
      el(
        "div",
        { className: "v-help v-mono" },
        tr("手机中继：{0}", relay.device_url) + (relay.pin ? ` · PIN ${relay.pin}` : ""),
      ),
    );
  } else if (server.url) {
    relayInfo.push(el("div", { className: "v-help v-mono" }, tr("MCP 地址：{0}", server.url)));
  }

  const modeSetting = (byKey && byKey.VIOLET_PHONE_SENSING_MODE) || {};
  const currentMode = String(modeSetting.value || sensing.configured || "auto");
  const effectiveMode = String(sensing.effective || (currentMode === "auto" ? "light" : currentMode));
  const modeChoices =
    Array.isArray(modeSetting.choices) && modeSetting.choices.length
      ? modeSetting.choices
      : [
          { value: "auto", label: tr("跟随人设自动（校园模板静默勿扰，其余低频轻提及）") },
          { value: "silent_dnd", label: tr("静默勿扰（仅判睡眠/勿扰，不写入提示词）") },
          { value: "light", label: tr("低频轻提及（主动联系前参考手机状态）") },
          { value: "full", label: tr("高参与（主动联系与日常聊天都参考）") },
        ];
  const effectiveLabels = {
    silent_dnd: tr("静默勿扰（仅判睡眠/勿扰）"),
    light: tr("低频轻提及"),
    full: tr("高参与"),
  };
  const modeSel = el(
    "select",
    {
      className: "v-select",
      onChange: async () => {
        modeSel.disabled = true;
        try {
          await put("/api/control/settings", {
            changes: { VIOLET_PHONE_SENSING_MODE: modeSel.value },
            reason: "phone-sensing-mode",
          });
          toast(tr("手机感知参与度已切换"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
          modeSel.disabled = false;
        }
      },
    },
    ...modeChoices.map((c) => el("option", { value: c.value, selected: c.value === currentMode }, tr(c.label))),
  );
  const modeHelp =
    currentMode === "auto"
      ? tr("当前人设自动生效：{0}", effectiveLabels[effectiveMode] || effectiveMode)
      : tr("手动锁定：{0}", effectiveLabels[effectiveMode] || effectiveMode);

  const tokIn = el("input", {
    className: "v-input",
    type: "password",
    placeholder: server.token_set
      ? tr("访问令牌已配置（输入新令牌可更新）")
      : tr("粘贴手机 Violet MCP 访问令牌"),
  });
  const connBtn = el(
    "button",
    {
      type: "button",
      className: "v-btn v-btn-primary v-btn-sm",
      onClick: async () => {
        const token = tokIn.value.trim();
        if (!token) {
          toast(tr("请先粘贴手机端访问令牌"), "err");
          return;
        }
        connBtn.disabled = true;
        try {
          await post("/api/control/phone-mcp/connect", { token });
          toast(tr("手机 MCP 令牌已保存并刷新连接"), "ok");
          reload();
        } catch (err) {
          toast(err.message, "err");
        } finally {
          connBtn.disabled = false;
        }
      },
    },
    server.token_set ? tr("更新令牌并重连") : tr("连接手机"),
  );

  return el(
    "div",
    { className: "v-card", id: "phone-mcp", dataset: { tilt: "1" } },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("手机感知（Violet MCP）")), el("p", { className: "v-card-sub" }, tr("连接 Android 手机，提供亮屏/电量/位置与生活动静感知"))),
      badge(statusText, statusTone),
    ),
    el(
      "div",
      { className: "v-card-body" },
      ...relayInfo,
      el(
        "div",
        { className: "v-field" },
        el("label", { className: "v-label" }, tr("手机感知参与度")),
        modeSel,
        el("div", { className: "v-help" }, modeHelp),
      ),
      el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("访问令牌")), tokIn),
      el("div", { className: "v-card-foot" }, connBtn),
    ),
  );
}

function buildMcpServersCard(toolsData, reload) {
  const servers = (toolsData && toolsData.servers) || [];
  const addPill = el(
    "button",
    {
      type: "button",
      className: "v-pill v-pill-primary",
      onClick: (ev) =>
        openFluidMorphModal({
          triggerEl: ev.currentTarget,
          title: tr("添加 MCP 工具服务器"),
          width: 520,
          height: 390,
          renderBody: (body, { close }) => {
            const nameIn = el("input", { className: "v-input", placeholder: tr("短名，例如 weather") });
            const urlIn = el("input", { className: "v-input", placeholder: "http://127.0.0.1:8765/mcp" });
            const tokIn = el("input", { className: "v-input", type: "password", placeholder: tr("可选 Bearer Token") });
            const save = el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-primary",
                onClick: async () => {
                  await post("/api/control/tools/servers", {
                    name: nameIn.value.trim(),
                    url: urlIn.value.trim(),
                    token: tokIn.value.trim() || undefined,
                  });
                  toast(tr("MCP 服务器已添加"), "ok");
                  close();
                  reload();
                },
              },
              tr("添加服务器"),
            );
            body.append(
              el(
                "div",
                { className: "v-col" },
                el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("服务器名称")), nameIn),
                el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("MCP URL")), urlIn),
                el("div", { className: "v-field" }, el("label", { className: "v-label" }, tr("密钥（可选）")), tokIn),
                el("div", { className: "v-row" }, save),
              ),
            );
          },
        }),
    },
    tr("添加 MCP"),
  );

  const list = el("div", { className: "v-list" });
  if (servers.length) {
    for (const s of servers) {
      list.appendChild(
        el(
          "div",
          { className: "v-item" },
          el(
            "div",
            { className: "v-item-main" },
            el("div", { className: "v-item-title" }, s.name),
            el("div", { className: "v-item-meta" }, tr("{0} 个工具 · {1}", (s.tools || []).length, s.url || s.transport || "mcp")),
          ),
          el(
            "div",
            { className: "v-row" },
            badge(s.enabled !== false ? tr("已启用") : tr("已停用"), s.enabled !== false ? "ok" : ""),
            el(
              "button",
              {
                type: "button",
                className: "v-btn v-btn-danger v-btn-sm",
                onClick: async () => {
                  await post(`/api/control/tools/servers/${encodeURIComponent(s.name)}/delete`, { confirm: true });
                  toast(tr("已移除 MCP 服务器"), "ok");
                  reload();
                },
              },
              tr("删除"),
            ),
          ),
        ),
      );
    }
  } else {
    list.appendChild(emptyState(tr("尚未添加自定义 MCP 工具服务器")));
  }

  return el(
    "section",
    { className: "v-card" },
    el(
      "div",
      { className: "v-card-head" },
      el("div", null, el("h3", { className: "v-card-title" }, tr("MCP 工具服务器")), el("p", { className: "v-card-sub" }, tr("集中管理只读查询与需审批写操作工具"))),
      el(
        "div",
        { className: "v-row" },
        el(
          "button",
          {
            type: "button",
            className: "v-btn v-btn-soft v-btn-sm",
            onClick: async () => {
              await post("/api/control/tools/refresh", {});
              toast(tr("已刷新工具目录"), "ok");
              reload();
            },
          },
          tr("刷新工具"),
        ),
        addPill,
      ),
    ),
    list,
  );
}
