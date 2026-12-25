"""WebView2 in a real Tk child HWND. All COM calls and event dispatch stay on Tk's STA."""
import ctypes
import json
import os
from pathlib import Path
import sys
from importlib.util import find_spec


class EmbeddedBoard:
    def __init__(self,frame,receive,error):
        self.frame=frame
        self.receive=receive
        self.error=error
        self.controller=self.core=self.task=None
        self.uri=self.after=None
        self.closed=False
        self.callbacks=[]
        self.sta=False
        try:
            self._start()
        except Exception:
            self.close()
            raise

    def _start(self):
        if sys.platform!='win32':
            raise RuntimeError('内嵌视图需要 Windows WebView2')
        self.sta=ctypes.windll.ole32.CoInitializeEx(None,2) in (0,1)
        if not self.sta:
            raise RuntimeError('无法初始化 WebView2 的窗口线程')
        if hasattr(sys,'_MEIPASS'):
            lib=Path(sys._MEIPASS)/'webview/lib'
        else:
            lib=Path(next(iter(find_spec('webview').submodule_search_locations)))/'lib'
        self.loader=ctypes.WinDLL(str(lib/'runtimes/win-x64/native/WebView2Loader.dll'))
        import clr
        clr.AddReference('System.Drawing')
        clr.AddReference(str(lib/'Microsoft.Web.WebView2.Core.dll'))
        from Microsoft.Web.WebView2.Core import CoreWebView2Environment
        from System import IntPtr
        from System.Drawing import Rectangle
        self.rectangle=Rectangle
        self.handle=IntPtr(self.frame.winfo_id())
        folder=Path(os.environ['LOCALAPPDATA'])/'SwitchingPowerSupplyDesign'/'PCB-WebView'
        self.task=CoreWebView2Environment.CreateAsync(None,str(folder),None)
        self.after=self.frame.after(20,self._poll)

    def _poll(self):
        self.after=None
        if self.closed:
            return
        try:
            # Never wait synchronously on an async COM operation. Tk pumps its events.
            if self.task.IsCompleted:
                if not hasattr(self,'environment'):
                    self.environment=self.task.Result
                    self.task=self.environment.CreateCoreWebView2ControllerAsync(self.handle)
                else:
                    self.controller=self.task.Result
                    self.core=self.controller.CoreWebView2
                    settings=self.core.Settings
                    settings.AreDevToolsEnabled=False
                    settings.AreDefaultContextMenusEnabled=False
                    settings.AreHostObjectsAllowed=False
                    settings.IsStatusBarEnabled=False
                    settings.IsZoomControlEnabled=False
                    self.core.NavigationStarting+=self._navigate
                    self.core.NavigationCompleted+=self._completed
                    self.core.NewWindowRequested+=self._new_window
                    self.core.WebMessageReceived+=self._receive
                    self.callbacks=[(event,self.frame.bind(event,self.resize,add='+'))
                                    for event in ('<Configure>','<Map>','<Unmap>')]
                    self.resize()
                    if self.uri:
                        self.core.Navigate(self.uri)
                    return
            self.after=self.frame.after(25,self._poll)
        except Exception as exc:
            self.error(str(exc).splitlines()[0])

    def resize(self,event=None):
        if self.controller is None or self.closed:
            return
        self.controller.IsVisible=bool(self.frame.winfo_ismapped())
        self.controller.Bounds=self.rectangle(0,0,max(1,self.frame.winfo_width()),max(1,self.frame.winfo_height()))

    def open(self,path):
        self.uri=Path(path).resolve().as_uri()
        if self.core:
            self.core.Navigate(self.uri)

    def send(self,data):
        if self.core and not self.closed:
            self.core.PostWebMessageAsJson(json.dumps(data,allow_nan=False))

    def _navigate(self,sender,args):
        args.Cancel=self.closed or str(args.Uri)!=self.uri

    def _completed(self,sender,args):
        if not self.closed and not args.IsSuccess and 'OperationCanceled' not in str(args.WebErrorStatus):
            self.receive(dict(type='error',message=str(args.WebErrorStatus)))

    def _new_window(self,sender,args):
        args.Handled=True

    def _receive(self,sender,args):
        # No Tk re-entry or synchronous navigation inside a WebView2 callback.
        if self.closed or str(args.Source)!=self.uri:
            return
        try:
            raw=args.TryGetWebMessageAsString()
            if raw and len(raw)<4096:
                msg=json.loads(raw)
                if isinstance(msg,dict):
                    self.receive(msg)
        except Exception:
            return

    def close(self):
        if self.closed:
            return
        self.closed=True
        if self.after:
            self.frame.after_cancel(self.after)
        for event,token in self.callbacks:
            self.frame.unbind(event,token)
        if self.core:
            self.core.WebMessageReceived-=self._receive
            self.core.NewWindowRequested-=self._new_window
            self.core.NavigationStarting-=self._navigate
            self.core.NavigationCompleted-=self._completed
        if self.controller:
            self.controller.Close()
        self.controller=self.core=self.task=None
        if self.sta:
            ctypes.windll.ole32.CoUninitialize()


def check_runtime(root):
    """Probe the frozen CLR, loader, real child HWND and two-way message channel offline."""
    from queue import SimpleQueue
    from tempfile import TemporaryDirectory
    from tkinter import Frame
    frame=Frame(root)
    frame.pack()
    events=SimpleQueue()
    passed=False
    def poll():
        nonlocal passed
        if not events.empty():
            event=events.get()
            if event=={'type':'ready'}:
                view.send({'type':'ping'})
            else:
                passed=event=={'type':'ping'}
                root.quit()
                return
        root.after(30,poll)
    with TemporaryDirectory(prefix='pcb-probe-',ignore_cleanup_errors=True) as tmp:
        path=Path(tmp)/'probe.html'
        path.write_text("""<script>
        const link=window.chrome.webview;
        link.addEventListener('message',e=>link.postMessage(JSON.stringify(e.data)));
        link.postMessage(JSON.stringify({type:'ready'}));
        </script>""",encoding='utf8')
        view=EmbeddedBoard(frame,events.put,events.put)
        try:
            view.open(path)
            root.after(20000,root.quit)
            poll()
            root.mainloop()
        finally:
            view.close()
    return passed
