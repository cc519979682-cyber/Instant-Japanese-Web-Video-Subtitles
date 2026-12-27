"""Chinese Windows setup and recovery panel. No web server or system-wide settings."""
from __future__ import annotations

import ctypes
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import __version__, control
from .config import APP_DIR, DATA_ROOT
from .profiles import Plan, active, detect, LABELS, OPTIONS, ready
from .provision import Provision, Cancelled, SetupError
from .service import host

BG = "#f1f5f6"
INK, SOFT = "#102b36", "#48616e"
TEAL, FOCUS, TINT, WHITE = "#076e65", "#06574f", "#dff5ee", "#ffffff"
EXT = APP_DIR / "extension"
log = logging.getLogger(__name__)


class Panel:
    def __init__(self, root, setup=False):
        self.root, self.setup = root, setup
        self.queue = queue.Queue()
        self.busy = False
        self.closing = False
        self.source = None
        self.cancel = threading.Event()
        self.countdown = None
        self.rec = None
        self.saved = active()
        self.tier = tk.StringVar(value=self.saved.tier if self.saved else "standard")
        self.extra = tk.BooleanVar(value=bool(self.saved and self.saved.multilingual))
        self.cpu = tk.BooleanVar(value=bool(self.saved and self.saved.device == "cpu"))
        self.profile_controls = []
        root.title("听幕 MimiCue   ·   控制台")
        root.configure(bg=BG)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.scale = max(.8, min(root.winfo_fpixels("1i")/96,
                                   (root.winfo_screenheight()-64)/639, 2.5))
        px=self.px
        try:
            self.icon=tk.PhotoImage(file=str(EXT/"icons/icon48.png"))
            root.iconphoto(True,self.icon)
        except tk.TclError:
            self.icon=None
        top=tk.Frame(root,bg=INK,padx=px(24),pady=px(16))
        top.pack(fill="x")
        if self.icon:
            tk.Label(top,image=self.icon,bg=INK).pack(side="left",padx=(0,px(12)))
        title=tk.Frame(top,bg=INK)
        title.pack(side="left")
        self.label(title,"听幕  MimiCue",21,WHITE,True).pack(anchor="w")
        self.label(title,"日语视频  /  本地中文字幕",12,"#acf0d9").pack(anchor="w")
        self.label(top,"v"+__version__,13,"#bfdbd7").pack(side="right")
        body=tk.Frame(root,bg=BG,padx=px(18),pady=px(14))
        body.pack(fill="both")
        box=self.card(body)
        line=self.row(box)
        self.label(line,"01   准备本地模型",16,INK,True).pack(side="left")
        self.device=self.label(line,"检测显卡中…",12)
        self.device.pack(side="right")
        choices=self.row(box,9)
        self.tiles={}
        for i,(key,desc) in enumerate(zip(OPTIONS,("K2  +  1.8B","Haas  +  1.8B","Haas  +  7B"))):
            choices.grid_columnconfigure(i,weight=1,uniform="tile")
            tile=tk.Radiobutton(choices,variable=self.tier,value=key,text=LABELS[key]+"\n"+desc,
                 command=self.change,indicatoron=False,bg="#edf2f4",fg=INK,selectcolor="#cdf3e8",
                 activebackground=TINT,activeforeground=FOCUS,highlightthickness=0,bd=0,
                 font=self.font(13,True),pady=px(7),relief="flat",offrelief="flat",cursor="hand2")
            tile.grid(row=0,column=i,sticky="ew",padx=(0,px(8) if i<2 else 0))
            self.profile_controls.append(tile)
            self.tiles[key]=tile
        self.summary=self.label(box,"正在检查已安装的模型…",12)
        self.summary.pack(anchor="w",pady=(px(7),0))
        other=self.row(box,3)
        for text,var in (("多语言识别包  +2.48 GB",self.extra),("仅用 CPU",self.cpu)):
            check=tk.Checkbutton(other,variable=var, text=text,command=self.change,font=self.font(12),
                  fg=INK,bg=WHITE,activebackground=WHITE,cursor="hand2",highlightthickness=0,padx=0)
            check.pack(side="left",padx=(0,px(16)))
            self.profile_controls.append(check)
        self.pick=self.button(other,"导入本地包",self.import_data,quiet=True)
        self.pick.pack(side="right")
        self.profile_controls.append(self.pick)
        status=self.row(box,10)
        self.step=self.label(status,"正在检测…",14,TEAL,True)
        self.step.pack(side="left")
        self.percent=self.label(status,"",12)
        self.percent.pack(side="right")
        style=ttk.Style(root)
        style.theme_use("clam")
        style.configure("MimiCue.Horizontal.TProgressbar",background=TEAL,troughcolor="#e3edee",
                        bordercolor=WHITE,lightcolor=TEAL,darkcolor=TEAL,thickness=px(7))
        self.bar=ttk.Progressbar(box,style="MimiCue.Horizontal.TProgressbar",maximum=1)
        self.bar.pack(fill="x",pady=(px(5),px(3)))
        self.note=self.label(box,"正在准备本机环境",12)
        self.note.configure(wraplength=px(514),justify="left")
        self.note.pack(anchor="w")
        actions=self.row(box,9)
        self.apply=self.button(actions,"准备模型",self.run)
        self.apply.pack(side="left")
        self.apply.configure(state="disabled")
        self.warm=self.button(actions,"提前加载",self.prewarm,quiet=True)
        self.warm.pack(side="left",padx=px(9))
        self.warm.configure(state="disabled")
        self.files=self.button(actions,"数据目录",lambda:os.startfile(str(DATA_ROOT)),quiet=True)
        self.files.pack(side="right")
        box=self.card(body)
        heading=self.row(box)
        self.label(heading,"02   连接浏览器",16,INK,True).pack(side="left")
        self.link=self.label(heading,"",12,TEAL,True)
        self.link.pack(side="right")
        self.label(box,"打开扩展管理页，启用「开发者模式」，选择「加载已解压的扩展程序」。",12).pack(anchor="w",pady=(px(6),0))
        self.label(box,"在文件夹选择框粘贴下方路径。已使用旧版时，请关闭旧版总开关。",12).pack(anchor="w")
        self.pathrow=self.row(box,7)
        self.folder=tk.Entry(self.pathrow,font=self.font(12),fg=INK,relief="flat",
                   readonlybackground="#edf2f4",textvariable=tk.StringVar(value=str(EXT)),state="readonly")
        self.folder.pack(side="left",ipady=px(5),fill="x",expand=True)
        self.button(self.pathrow,"复制路径",self.copy,quiet=True).pack(side="right",padx=(px(8),0))
        buttons=self.row(box,8)
        for name in ("Chrome","Edge"):
            self.button(buttons,"打开 "+name,lambda n=name:self.browser(n)).pack(side="left",padx=(0,px(8)))
        self.button(buttons,"扩展目录",lambda:os.startfile(str(EXT)),quiet=True).pack(side="right")
        self.footer=self.label(body,"模型下载需联网。语音识别和翻译均在电脑上运行。",12,SOFT)
        self.footer.pack(anchor="center")
        root.update_idletasks()
        width=max(px(584),root.winfo_reqwidth())
        height=root.winfo_reqheight()
        x=max(0,(root.winfo_screenwidth()-width)//2)
        y=max(0,(root.winfo_screenheight()-height-40)//2)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(width,height)
        root.resizable(True,True)
        root.after(100,self.pump)
        root.after(120,self.check_link)
        self.worker(lambda:("device",detect()))

    def px(self,n):
        return round(self.scale*n)

    def font(self,n,bold=False):
        return ("Microsoft YaHei UI",-self.px(n),"bold" if bold else "normal")

    def label(self,parent,text,n=13,fg=SOFT,bold=False):
        return tk.Label(parent,text=text,font=self.font(n,bold),fg=fg,bg=parent["bg"],bd=0,padx=0,pady=0)

    def card(self,parent):
        f=tk.Frame(parent,bg=WHITE,padx=self.px(17),pady=self.px(13))
        f.pack(fill="x",pady=(0,self.px(11)))
        return f

    def row(self,parent,top=0):
        f=tk.Frame(parent,bg=parent["bg"])
        f.pack(fill="x",pady=(self.px(top),0))
        return f

    def button(self,parent,text,cmd,quiet=False):
        return tk.Button(parent,text=text,command=cmd,relief="flat",font=self.font(13,True),
                         padx=self.px(13),pady=self.px(5),bg=TINT if quiet else TEAL,
                         fg=FOCUS if quiet else WHITE,activebackground=FOCUS,
                         activeforeground=WHITE,cursor="hand2",bd=0,disabledforeground="#899c9d")

    def check_link(self):
        connected=(DATA_ROOT/"extension.connected").is_file()
        self.link.configure(text="已收到扩展连接" if connected else "等待首次连接")
        self.root.after(1500,self.check_link)

    def copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(str(EXT))
        self.footer.configure(text="扩展路径已复制，在选择文件夹时按 Ctrl + V 粘贴。")

    def browser(self,name):
        import winreg
        exe,url=("chrome.exe","chrome://extensions/") if name=="Chrome" else ("msedge.exe","edge://extensions/")
        self.copy()
        for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive,"Software\\Microsoft\\Windows\\CurrentVersion\\App Paths\\"+exe) as k:
                    path=Path(winreg.QueryValueEx(k,"")[0].strip('"'))
                if path.is_file() and path.name.lower()==exe:
                    subprocess.Popen([str(path),url])
                    break
            except OSError:
                continue
        self.footer.configure(text=f"路径已复制。若未打开扩展管理页，在地址栏输入 {url}")

    def worker(self,fn):
        def task():
            try:
                answer=fn()
            except Cancelled:
                answer=("cancel",)
            except Exception as e:
                log.exception("Control panel action failed")
                answer=("error",str(e) if isinstance(e,SetupError) else
                        f"操作未完成（{type(e).__name__}），请检查网络或数据目录中的 logs 文件夹。")
            self.queue.put(answer)
        threading.Thread(target=task,daemon=True).start()

    def selected(self):
        device = "cpu" if self.cpu.get() else (self.rec.device if self.rec and self.rec.device!="cpu" else "auto")
        if self.saved and self.saved.device == "auto" and not self.cpu.get():
            device = "auto"
        return Plan(self.tier.get(), self.extra.get(), device)

    def change(self):
        if self.countdown:
            self.root.after_cancel(self.countdown)
            self.countdown=None
        plan=self.selected()
        ok=ready(self.saved) and self.saved==plan
        self.summary.configure(text=f"推荐{LABELS[self.rec.tier] if self.rec else '均衡'}档   ·   组件合计 {plan.total/1e9:.2f} GB   ·   自动复用校验通过的本机模型")
        self.step.configure(text="模型已就绪" if ok else "等待配置",fg=TEAL)
        self.note.configure(text="开启扩展后刷新视频页，即可开始观看。" if ok else "更换档位会重启听幕服务。已下载的其他模型会保留。")
        self.bar["value"]=1 if ok else 0
        self.percent.configure(text="100%" if ok else "")
        self.apply.configure(text="检查与修复" if ok else "下载并启用",state="normal" if self.rec else "disabled")
        self.warm.configure(state="normal" if ok else "disabled")

    def tick(self,n):
        if n==0:
            self.countdown=None
            self.run()
            return
        self.note.configure(text=f"{n} 秒后自动准备推荐档，点选任一档可取消倒计时。")
        self.countdown=self.root.after(1000,self.tick,n-1)

    def import_data(self):
        self.change()
        path=filedialog.askdirectory(title="选择包含模型或已下载组件的文件夹",mustexist=True)
        if path:
            self.source=Path(path)
            self.note.configure(text="将优先读取所选目录，缺少的组件会联网补齐。")
            self.apply.configure(text="导入并启用")

    def lock(self,flag):
        self.busy=flag
        for w in self.profile_controls:
            w.configure(state="disabled" if flag else "normal")
        if flag:
            self.warm.configure(state="disabled")
            self.apply.configure(text="暂停准备",state="normal")
        else:
            self.change()

    def prewarm(self):
        self.lock(True)
        self.apply.configure(state="disabled")
        self.step.configure(text="正在预加载")
        def load():
            host.start_service()
            return ("warm",)
        self.worker(load)

    def run(self):
        if self.busy:
            self.cancel.set()
            self.apply.configure(text="暂停中…",state="disabled")
            return
        self.change()
        self.cancel.clear()
        self.lock(True)
        plan=self.selected()
        source=self.source
        def install():
            stamp=[0]
            def report(title,detail,n,total):
                if time.monotonic()-stamp[0]>.12 or n==total:
                    self.queue.put(("progress",title,detail,n,total))
                    stamp[0]=time.monotonic()
            if getattr(sys,"frozen",False):
                host.register()
            Provision(report=report,cancel=self.cancel,source=source).run(plan,control.activate)
            return ("done",plan)
        self.worker(install)

    def pump(self):
        while not self.queue.empty():
            evt=self.queue.get()
            tag=evt[0]
            if tag=="device":
                self.rec,card=evt[1]
                self.device.configure(text=card[:36])
                if not self.saved:
                    self.tier.set(self.rec.tier)
                    self.cpu.set(self.rec.device=="cpu")
                self.change()
                if self.setup and not ready(self.saved):
                    self.tick(5)
            elif tag=="progress":
                _,title,detail,n,total=evt
                self.step.configure(text=title)
                self.note.configure(text=detail)
                self.bar["value"]=n/total
                self.percent.configure(text=f"{n/1e9:.2f} / {total/1e9:.2f} GB   ·   {n/total:.0%}")
            else:
                if self.closing:
                    self.root.destroy()
                    return
                if tag=="done":
                    self.saved=evt[1]
                    self.source=None
                self.lock(False)
                if tag=="cancel":
                    self.note.configure(text="已暂停并保留下载进度，点击继续即可恢复。")
                    self.apply.configure(text="继续准备")
                elif tag=="error":
                    self.step.configure(text="需要处理",fg="#a13735")
                    self.note.configure(text=evt[1])
                    self.apply.configure(text="重试")
                elif tag=="warm":
                    self.note.configure(text="后台已启动。首次使用需几秒钟载入模型，空闲约 10 分钟后释放。")
                elif tag=="done":
                    self.note.configure(text="校验完成。请先加载扩展，已打开的视频页请刷新一次。")
        self.root.after(100,self.pump)

    def close(self):
        if self.busy:
            if not messagebox.askyesno("听幕","要停止当前操作并退出吗？未完成的下载进度会保留。",parent=self.root):
                return
            self.closing=True
            self.cancel.set()
            self.note.configure(text="正在安全停止…")
        else:
            self.root.destroy()


def show(setup=False):
    if os.name=="nt":
        ctypes.windll.user32.SetProcessDPIAware()
    root=tk.Tk()
    Panel(root,setup)
    root.mainloop()
    return 0
