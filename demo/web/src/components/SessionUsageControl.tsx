import { ChartNoAxesCombined, ChevronUp, Database } from "lucide-react";
import { useMemo } from "react";
import type { Message, ModelUsageSample } from "../types";
import "./session-usage.css";

const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const exact = new Intl.NumberFormat("zh-CN");
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });

function summarize(messages: Message[]) {
  let turns = 0;
  let steps = 0;
  let samples = 0;
  let input = 0;
  let output = 0;
  let cached = 0;
  let cacheInput = 0;
  let decodeTokens = 0;
  let decodeMs = 0;
  let latest: ModelUsageSample | undefined;
  let hasUntrackedTurns = false;

  for (const message of messages) {
    if (message.role !== "assistant") continue;
    const usage = message.process?.model_usage;
    if (!usage) {
      hasUntrackedTurns ||= /^(job|turn)-\d+-assistant$/.test(message.id) && Boolean(message.content);
      continue;
    }
    turns += 1;
    steps += usage.steps;
    for (const sample of usage.samples) {
      samples += 1;
      input += sample.input_tokens;
      output += sample.output_tokens;
      if (sample.cached_input_tokens !== null) {
        cached += sample.cached_input_tokens;
        cacheInput += sample.input_tokens;
      }
      if (sample.decode_ms && sample.output_tokens > 0) {
        decodeTokens += sample.output_tokens;
        decodeMs += sample.decode_ms;
      }
      if (!latest || sample.sampled_at >= latest.sampled_at) latest = sample;
    }
  }

  return {
    turns, steps, samples, input, output, cached, latest, hasUntrackedTurns,
    cacheHit: cacheInput > 0 ? cached / cacheInput : null,
    tokensPerSecond: decodeMs > 0 ? (decodeTokens * 1000) / decodeMs : null,
  };
}

export function SessionUsageControl({ messages, disclosureGroup }: { messages: Message[]; disclosureGroup: string }) {
  const stats = useMemo(() => summarize(messages), [messages]);
  const latest = stats.latest;
  const occupancy = latest?.context_window ? latest.input_tokens / latest.context_window : null;
  const cacheLabel = stats.cacheHit === null ? "—" : percent.format(stats.cacheHit);
  const contextLabel = occupancy !== null
    ? percent.format(occupancy)
    : latest ? `${compact.format(latest.input_tokens)} tok` : "—";
  const speedLabel = stats.tokensPerSecond === null ? "—" : `${exact.format(Math.round(stats.tokensPerSecond))} tok/s`;

  return (
    <details className="session-usage" name={disclosureGroup} data-composer-disclosure>
      <summary aria-label="会话统计" title="查看会话统计明细">
        <span className="session-usage__group">
          <ChartNoAxesCombined size={13} aria-hidden="true" />
          <span>{stats.turns} 轮 · {stats.steps} 步</span>
          {stats.tokensPerSecond !== null ? <span>{speedLabel}</span> : null}
        </span>
        <span className="session-usage__group">
          <Database size={13} aria-hidden="true" />
          <span>{stats.samples ? `${compact.format(stats.input + stats.output)} tok` : "用量 —"}</span>
          <span>缓存命中 {cacheLabel}</span>
        </span>
        <span className="session-usage__group">
          {occupancy !== null ? <progress aria-hidden="true" max={1} value={Math.min(1, occupancy)} /> : null}
          <span>上下文 {contextLabel}</span>
          <ChevronUp className="session-usage__chevron" size={13} aria-hidden="true" />
        </span>
      </summary>
      <div className="session-usage__details" role="region" aria-label="会话统计明细">
        <dl>
          <dt>已记录的模型调用</dt>
          <dd>{stats.turns} 轮 · {stats.steps} 步</dd>
          <dt>生成速度</dt>
          <dd>{speedLabel}</dd>
          <dt>累计用量</dt>
          <dd>{stats.samples ? `${exact.format(stats.input + stats.output)} tok` : "—"}</dd>
          <dt>输入用量</dt>
          <dd>{stats.samples ? `${exact.format(stats.input)} tok` : "—"}</dd>
          <dt>输出用量</dt>
          <dd>{stats.samples ? `${exact.format(stats.output)} tok` : "—"}</dd>
          <dt>缓存命中{stats.cacheHit !== null ? `（${cacheLabel}）` : ""}</dt>
          <dd>{stats.cacheHit !== null ? `${exact.format(stats.cached)} tok` : "—"}</dd>
          <dt>最近上报的上下文</dt>
          <dd>
            {latest ? `${exact.format(latest.input_tokens)} / ${latest.context_window ? exact.format(latest.context_window) : "—"} tok` : "—"}
          </dd>
          {latest?.model ? (
            <>
              <dt>最近上报用量的模型</dt>
              <dd>{latest.model}</dd>
            </>
          ) : null}
        </dl>
        {stats.samples < stats.steps ? <p>{stats.samples} / {stats.steps} 步已返回用量。</p> : null}
        {stats.hasUntrackedTurns ? <p>用量从启用统计后开始记录。</p> : null}
        <p>统计当前会话主 Agent 的模型调用。缓存命中率按上报缓存明细的请求计算。</p>
      </div>
    </details>
  );
}
