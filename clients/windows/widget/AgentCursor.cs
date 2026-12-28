// Freefall's own cursor: a small coloured pointer showing where it is working.
// Drawn only; click-through, never takes focus, and left out of screenshots.

using System;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Shapes;

namespace FreefallWidget
{
    public sealed class AgentCursor
    {
        private const int GWL_EXSTYLE = -20;
        private const int WS_EX_TRANSPARENT = 0x20;
        private const int WS_EX_TOOLWINDOW = 0x80;
        private const int WS_EX_NOACTIVATE = 0x08000000;
        private const uint WDA_EXCLUDEFROMCAPTURE = 0x11;
        private const uint SWP_NOSIZE = 0x1;
        private const uint SWP_NOACTIVATE = 0x10;
        private static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);

        [DllImport("user32.dll")]
        private static extern int GetWindowLong(IntPtr hwnd, int index);
        [DllImport("user32.dll")]
        private static extern int SetWindowLong(IntPtr hwnd, int index, int value);
        [DllImport("user32.dll")]
        private static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
        [DllImport("user32.dll")]
        private static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint affinity);

        private Window _window;
        private IntPtr _handle;

        /// <summary>Moves the cursor to "X Y" in physical screen pixels.</summary>
        public void Show(string point)
        {
            string[] parts = (point ?? "").Split(' ');
            int x, y;
            if (parts.Length != 2
                || !int.TryParse(parts[0], NumberStyles.Integer, CultureInfo.InvariantCulture, out x)
                || !int.TryParse(parts[1], NumberStyles.Integer, CultureInfo.InvariantCulture, out y))
                return;
            if (_window == null) Create();
            // One pixel off the tip, so the point itself stays free to click.
            SetWindowPos(_handle, HWND_TOPMOST, x + 1, y + 1, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE);
        }

        public void Remove()
        {
            if (_window == null) return;
            _window.Close();
            _window = null;
        }

        private void Create()
        {
            Path arrow = new Path();
            arrow.Data = Geometry.Parse("M 1,1 L 1,22 L 7,17 L 11,26 L 15,24 L 11,16 L 19,16 Z");
            arrow.Fill = new SolidColorBrush(Color.FromRgb(0xFF, 0x6A, 0x3D));
            arrow.Stroke = Brushes.White;
            arrow.StrokeThickness = 1.5;

            _window = new Window
            {
                WindowStyle = WindowStyle.None,
                AllowsTransparency = true,
                Background = Brushes.Transparent,
                ResizeMode = ResizeMode.NoResize,
                ShowInTaskbar = false,
                ShowActivated = false,
                Topmost = true,
                Width = 22,
                Height = 30,
                Content = arrow
            };
            _handle = new WindowInteropHelper(_window).EnsureHandle();
            SetWindowLong(_handle, GWL_EXSTYLE,
                GetWindowLong(_handle, GWL_EXSTYLE) | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE);
            SetWindowDisplayAffinity(_handle, WDA_EXCLUDEFROMCAPTURE);
            _window.Show();
        }
    }
}
