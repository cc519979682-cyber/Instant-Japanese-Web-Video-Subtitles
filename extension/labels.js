// UI only. Keep protocol language identifiers stable across upgrades.
globalThis.subtitleZh = (() => {
  const names = {
    original:"原文（不翻译）", Chinese:"简体中文", English:"英语", Japanese:"日语", Cantonese:"粤语",
    Korean:"韩语", Spanish:"西班牙语", French:"法语", German:"德语", Russian:"俄语",
    Portuguese:"葡萄牙语", Italian:"意大利语", Arabic:"阿拉伯语", Hindi:"印地语",
    Indonesian:"印度尼西亚语", Vietnamese:"越南语", Thai:"泰语", Turkish:"土耳其语",
    Dutch:"荷兰语", Polish:"波兰语", Swedish:"瑞典语", Danish:"丹麦语", Finnish:"芬兰语",
    Czech:"捷克语", Greek:"希腊语", Romanian:"罗马尼亚语", Hungarian:"匈牙利语", Persian:"波斯语",
    Malay:"马来语", Filipino:"菲律宾语", Macedonian:"马其顿语", Ukrainian:"乌克兰语",
    Hebrew:"希伯来语", Norwegian:"挪威语"
  };
  const messages = {
    starting:"正在读取视频音轨…", loading:"正在加载本地模型…", working:"正在生成字幕…",
    downloading:"正在预读音频…", ready:"字幕已就绪", off:"已关闭字幕",
    disconnected:"本地程序已断开，播放视频时会重连。", protected:"视频受保护，无法自动预读。",
    live:"直播无法预读，可在插件中开启极速听译。", unsupported:"无法预读视频，可在插件中开启极速听译。",
    "live-starting":"正在启动极速听译…", "live-on":"正在听译当前标签页",
    "assist-on":"正在听译当前视频", "assist-start":"正在准备自动听译…",
    error:"字幕暂不可用，请刷新页面重试。"
  };
  function status(data={}) {
    const state=data.state || "";
    if (state==="live-starting" && data.message==="正在恢复听译…") return data.message;
    if (state==="error") {
      const m=data.message || "";
      if (/^请打开听幕控制台|^听幕启动失败/.test(m)) return m;
      if (/模型|models? not ready|download:|model server/i.test(m)) return "本地模型暂未就绪，请稍后再试。";
      if (/安装|installed|native host/i.test(m)) return "未连接到本地字幕程序，请检查安装。";
      if (/启动|start|could not reach|connect|本地程序/i.test(m)) return "本地程序连接失败，请先启动字幕服务。";
      if (/tab|capture|共享|听译|音频|audio|权限/i.test(m)) return "无法读取音频，请确认视频有声并重新开启听译。";
    }
    return messages[state] || "等待本地字幕程序…";
  }
  function tier(data={}) {
    const s=data.tier || "";
    if (data.state==="live-on") return "极速听译 · 当前标签页";
    if (data.state==="assist-on") return "本地识别 · 停顿时复核译文";
    if (/direct|直连/i.test(s)) return "视频音轨";
    if (/cache|缓存/i.test(s)) return "本地缓存";
    if (/extractor|site|整片/i.test(s)) return "网站音轨";
    return "";
  }
  function size(n) {return Number.isFinite(Number(n))?Math.max(16,Math.min(56,Math.round(Number(n)))):30;}
  return {names,status,tier,size};
})();
