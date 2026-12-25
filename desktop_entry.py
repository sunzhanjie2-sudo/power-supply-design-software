"""Lightweight system-architecture entry; load the numerical GUI on demand."""
import multiprocessing


def main():
    multiprocessing.freeze_support()
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == '--transformer-preview':
        from transformer_preview_host import main as preview_main
        raise SystemExit(preview_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == '--field-worker':
        from field_worker import main as field_main
        raise SystemExit(field_main(sys.argv[2:]))
    # Keep native text sharp and geometry in physical pixels on high-DPI PCs.
    if sys.platform == 'win32':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    import tkinter as tk
    from system_workspace_ui import SystemWorkspace
    root = tk.Tk()
    if sys.argv[1:] == ['--pcb-preview-check']:
        # Separate from general startup: other pages need neither WebView2 nor KiCad.
        root.withdraw()
        from pcb_webview import check_runtime
        try:
            passed=check_runtime(root)
        finally:
            root.destroy()
        raise SystemExit(0 if passed else 1)
    if sys.argv[1:] == ['--release-check']:
        root.withdraw()
        try:
            import power_kernel  # Validate the packaged ABI in forced C++ builds.
            if getattr(sys, 'frozen', False):
                import os
                if (os.environ.get('POWER_DESIGN_KERNEL', '').lower() == 'cpp'
                        and not power_kernel.flyback_phase_available()):
                    raise RuntimeError('验证包缺少多绕组反激周期计算所需的数值接口')
                from batch_execution import verify_packaged_pool
                verify_packaged_pool()
            SystemWorkspace(root, recovery=False).initialize()
            root.update_idletasks()
        finally:
            root.destroy()
        return
    SystemWorkspace(root)
    root.mainloop()


if __name__ == '__main__':
    main()
