// Entry point for the Freefall Widget (WPF, .NET Framework 4.8).
//
//   freefall-widget.exe              show the floating widget
//   freefall-widget.exe --selftest   run the text/command-parser checks (exit 0 = pass)

using System;
using System.Runtime.InteropServices;
using System.Windows;

namespace FreefallWidget
{
    public static class Program
    {
        [DllImport("kernel32.dll")]
        private static extern bool AttachConsole(int processId);

        [STAThread]
        public static int Main(string[] args)
        {
            if (args != null && args.Length > 0 && args[0] == "--selftest")
            {
                try { AttachConsole(-1); } catch (Exception) { }
                return SelfTest.Run();
            }

            Application app = new Application();
            app.ShutdownMode = ShutdownMode.OnMainWindowClose;
            MainWindow window = new MainWindow();
            app.Run(window);
            return 0;
        }
    }
}
