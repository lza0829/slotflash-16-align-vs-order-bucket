import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api";

function lamp(role, color) {
  const cls = role === "现运行" ? "run" : color === "绿" ? "ok" : color === "红" ? "bad" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {role}/{color}
    </span>
  );
}

function bootLamp(color) {
  const cls = color === "绿" ? "ok" : color === "红" ? "bad" : color === "黄" ? "run" : "";
  return (
    <span className={`slot-lamp ${cls}`}>
      <i />
      {color}
    </span>
  );
}

// 近单灯语：在途=青、完好=绿、失败=红、其余灰
function nearLampCls(lampText) {
  if (lampText === "完好") return "ok";
  if (lampText === "失败") return "bad";
  if (lampText === "在途") return "run";
  return "";
}

function NearLamp({ text }) {
  return (
    <span className={`slot-lamp ${nearLampCls(text)}`}>
      <i />
      {text}
    </span>
  );
}

export default function Align() {
  const [data, setData] = useState(null);
  const [听谁, set听谁] = useState("页");
  const [correction, setCorrection] = useState(null);

  const load = useCallback(() => {
    api.align(听谁).then(setData);
  }, [听谁]);

  useEffect(() => {
    load();
  }, [load]);

  const refresh = () => {
    api.refreshNear().then((r) => {
      setCorrection(r);
      load();
    });
  };

  if (!data) return <p className="muted">加载中…</p>;

  const slots = data.闪槽投影 || [];
  const boots = data.启动链投影 || [];
  const orders = data.写闪近单 || [];
  const policy = data.回退拨 || {};
  const caliber = data.近单口径 || {};

  return (
    <div className="stack">
      <section className="panel">
        <h1>校验屏</h1>
        <p className="muted">把闪槽角色、启动链色、近单状态拉到同一屏对读。</p>
        <p className="mono">
          回退拨：{policy.mode || "—"} / {policy.hold_sec ?? "—"}s
        </p>
      </section>

      <section className="panel">
        <h2>闪槽投影</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>槽</th>
              <th>角色灯</th>
              <th>写态</th>
              <th>板现运行</th>
            </tr>
          </thead>
          <tbody>
            {slots.map((r) => (
              <tr key={`${r.board_id}-${r.slot_key}`}>
                <td>{r.board_name}</td>
                <td>{r.slot_key}</td>
                <td>{lamp(r.role, r.boot_color)}</td>
                <td>{r.write_state}</td>
                <td className="cyan">{r.active_slot}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <h2>启动链投影</h2>
        <table className="table">
          <thead>
            <tr>
              <th>板卡</th>
              <th>启动色</th>
              <th>连败</th>
              <th>在途槽</th>
            </tr>
          </thead>
          <tbody>
            {boots.map((r) => (
              <tr key={r.board_id}>
                <td>#{r.board_id}</td>
                <td>{bootLamp(r.color)}</td>
                <td>{r.fail_streak}</td>
                <td>{r.pending_slot || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 style={{ margin: 0 }}>写闪近单 · 三路对读</h2>
          <div className="row" style={{ margin: 0 }}>
            <label className="mono muted">听谁</label>
            <select value={听谁} onChange={(e) => set听谁(e.target.value)}>
              <option value="页">页状态灯（真源）</option>
              <option value="投影戳">近单投影戳（缓存呈现）</option>
            </select>
            <button className="btn" onClick={refresh}>
              刷近单投影纠偏
            </button>
          </div>
        </div>

        <p className="mono muted" style={{ marginTop: "0.6rem" }}>
          全局口径：{caliber.真源} 为真源；{caliber.投影定位}
        </p>
        <p className={`mono ${data.近单全收敛 ? "cyan" : "coral"}`}>
          {data.近单全收敛
            ? "✔ 页灯 / 投影戳 / 槽旁读 三路一致，无双账"
            : `✖ 检出 ${data.近单分叉数} 条分叉（红行），点「刷近单投影纠偏」即向页灯收敛`}
        </p>
        {correction && (
          <p className="mono cyan">
            最近一次刷投影：纠偏 {correction.纠偏条数} 条
          </p>
        )}

        <table className="table">
          <thead>
            <tr>
              <th>ID</th>
              <th>板卡/槽</th>
              <th>页状态灯（真源）</th>
              <th>近单投影戳</th>
              <th>目标槽旁读</th>
              <th>对读结论</th>
            </tr>
          </thead>
          <tbody>
            {orders.length === 0 ? (
              <tr>
                <td colSpan={6} className="muted">
                  暂无近单
                </td>
              </tr>
            ) : (
              orders.map((r) => (
                <tr key={r.id} className={r.三方一致 ? "" : "row-diverge"}>
                  <td>{r.id}</td>
                  <td>
                    {r.board_name}/{r.target_slot}
                  </td>
                  <td>
                    <NearLamp text={r.页灯} />
                    <div className="mono muted dim">
                      {r.页状态} · v{r.页版本}
                    </div>
                  </td>
                  <td>
                    <NearLamp text={r.投影灯} />
                    <div className="mono muted dim">
                      {r.投影状态} · 戳v{r.投影戳版本 ?? "—"}/源v{r.投影源版本 ?? "—"}
                    </div>
                  </td>
                  <td>
                    <span className="mono">{r.槽旁读状态}</span>
                    <div className="mono muted dim">fw-{r.槽固件 ?? "—"}</div>
                  </td>
                  <td>
                    {r.三方一致 ? (
                      <span className="cyan mono">一致</span>
                    ) : (
                      <span className="coral mono">
                        分叉{!r.投影跟页 ? "·投影离页" : ""}
                        {!r.槽跟页 ? "·槽离页" : ""}
                      </span>
                    )}
                    <div className="mono muted dim">听{r.听}</div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </section>
    </div>
  );
}
