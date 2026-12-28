// UI logic for the Freefall Widget: a small always-on-top card that runs the
// Freefall CLI as a hidden child process and mirrors what it is doing, with
// Stop (Esc twice), live-mode confirmation, and the CLI's own risk prompts.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Threading;

namespace FreefallWidget
{
    public partial class MainWindow : Window
    {
        private const int HotkeyId = 0x4657; // "FW"
        private const int WM_HOTKEY = 0x0312;
        private const uint MOD_ALT = 0x0001;
        private const uint MOD_CONTROL = 0x0002;
        private const uint MOD_SHIFT = 0x0004;
        private const uint MOD_NOREPEAT = 0x4000;
        private const uint VK_SPACE = 0x20;

        private const double ExpandedWidth = 472;
        private const double CollapsedWidth = 268;

        [DllImport("user32.dll")]
        private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

        [DllImport("user32.dll")]
        private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

        private static readonly Brush Ink = Frozen("#FFF3F4F7");
        private static readonly Brush Ink2 = Frozen("#FFA4A9B5");
        private static readonly Brush Ink3 = Frozen("#FF6D7380");
        private static readonly Brush Sunken = Frozen("#FF15171C");
        private static readonly Brush Canopy = Frozen("#FFFF7246");
        private static readonly Brush CanopyDeep = Frozen("#FFF0582B");
        private static readonly Brush Hold = Frozen("#FFFFBB2E");
        private static readonly Brush Landed = Frozen("#FF38C98B");
        private static readonly Brush Cutaway = Frozen("#FFFF5577");
        private static readonly Brush Sky = Frozen("#FF7EAFFF");

        private static readonly Geometry CheckGeometry = Geometry.Parse("M3,9 L7.3,13.3 L16,4.7");
        private static readonly Geometry StopGeometry = Geometry.Parse("M4.5,4.5 L11.5,4.5 L11.5,11.5 L4.5,11.5 Z");
        private static readonly Geometry BangGeometry = Geometry.Parse("M8,2.5 L8,10.2 M8,15.4 L8,16.2");

        private readonly CliRunner _runner;
        private readonly AgentCursor _cursor = new AgentCursor();
        private readonly DispatcherTimer _timer;
        private readonly DispatcherTimer _pulseTimer;
        private readonly Dictionary<string, FeedRow> _rows = new Dictionary<string, FeedRow>();

        private IntPtr _hwnd;
        private HwndSource _source;
        private bool _hotkeyOk;

        private bool _liveMode;
        private bool _collapsed;
        private bool _autoCollapsed;
        private bool _confirmExpanded;
        private bool _runLive;
        private bool _stopping;
        private bool _resultShown;
        private bool _pulsing;
        private bool _loaded;

        private DateTime _startedUtc;
        private FeedRow _placeholderRow;
        private ResultInfo _pendingResult;
        private string _logPath;
        private string _lastStderr;

        public MainWindow()
        {
            InitializeComponent();

            _runner = new CliRunner(Dispatcher);
            _runner.StdoutLine += OnStdoutLine;
            _runner.StderrLine += OnStderrLine;
            _runner.ConfirmRequested += OnConfirmRequested;
            _runner.StoppingNotice += OnStopping;
            _runner.Exited += OnExited;

            _timer = new DispatcherTimer(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(200) };
            _timer.Tick += delegate { UpdateTimer(); };

            _pulseTimer = new DispatcherTimer(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(480) };
            _pulseTimer.Tick += delegate
            {
                StatusDot.Opacity = StatusDot.Opacity > 0.6 ? 0.3 : 1.0;
            };

            Header.MouseLeftButtonDown += OnHeaderMouseDown;
            HeaderStopButton.Click += delegate { StopRun(); };
            StopButton.Click += delegate { StopRun(); };
            CollapseButton.Click += delegate
            {
                _autoCollapsed = false;
                _confirmExpanded = false;
                SetCollapsed(!_collapsed);
            };
            RunButton.Click += delegate { OnRunPressed(); };
            InputBox.TextChanged += delegate
            {
                Placeholder.Visibility = string.IsNullOrEmpty(InputBox.Text) ? Visibility.Visible : Visibility.Collapsed;
            };
            InputBox.PreviewKeyDown += OnInputKeyDown;
            ModeDryButton.Click += delegate { SetMode(false); };
            ModeLiveButton.Click += delegate { SetMode(true); };
            AllowButton.Click += delegate { AnswerConfirm(true); };
            DenyButton.Click += delegate { AnswerConfirm(false); };
            LogButton.Click += delegate { OpenLog(); };

            Loaded += delegate
            {
                _loaded = true;
                PositionTopCenter();
                InputBox.Focus();
            };
            Closing += delegate { _runner.StopAndWait(2000); };
            Closed += delegate
            {
                _timer.Stop();
                _pulseTimer.Stop();
                if (_source != null) _source.RemoveHook(WndProc);
                if (_hotkeyOk && _hwnd != IntPtr.Zero) UnregisterHotKey(_hwnd, HotkeyId);
            };

            SetMode(true);
            SetStatus("Ready", Canopy, false);
            SetInputEnabled(true);
        }

        private static Brush Frozen(string hex)
        {
            SolidColorBrush b = (SolidColorBrush)new BrushConverter().ConvertFromString(hex);
            b.Freeze();
            return b;
        }

        // ------------------------------------------------------------------
        // Window chrome: hotkey, dragging, collapse, placement
        // ------------------------------------------------------------------

        protected override void OnSourceInitialized(EventArgs e)
        {
            base.OnSourceInitialized(e);
            _hwnd = new WindowInteropHelper(this).Handle;
            _source = HwndSource.FromHwnd(_hwnd);
            if (_source != null) _source.AddHook(WndProc);
            _hotkeyOk = RegisterHotKey(_hwnd, HotkeyId, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE);
            if (!_hotkeyOk)
            {
                _hotkeyOk = RegisterHotKey(_hwnd, HotkeyId, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_SPACE);
                if (_hotkeyOk)
                {
                    HotkeyHint.Text = "Ctrl+Alt+Shift+Space";
                    HotkeyHint.ToolTip = "Global shortcut: show or hide Freefall Widget";
                }
            }
            if (!_hotkeyOk)
            {
                HotkeyHint.Text = "Hotkey in use";
                HotkeyHint.ToolTip = "Ctrl+Alt+Space is already taken by another app, so the global shortcut is off. Close and reopen the widget to try again.";
            }
        }

        private IntPtr WndProc(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
        {
            if (msg == WM_HOTKEY && wParam.ToInt32() == HotkeyId)
            {
                ToggleVisible();
                handled = true;
            }
            return IntPtr.Zero;
        }

        private void ToggleVisible()
        {
            if (IsVisible)
            {
                Hide();
            }
            else
            {
                Show();
                Topmost = true;
                Activate();
                if (!_runner.IsRunning && !_collapsed) InputBox.Focus();
            }
        }

        private void OnHeaderMouseDown(object sender, MouseButtonEventArgs e)
        {
            if (e.ClickCount == 2)
            {
                _autoCollapsed = false;
                _confirmExpanded = false;
                SetCollapsed(!_collapsed);
                return;
            }
            if (e.ButtonState == MouseButtonState.Pressed)
            {
                try { DragMove(); } catch (Exception) { }
                ClampToWorkArea();
            }
        }

        private void PositionTopCenter()
        {
            Rect wa = SystemParameters.WorkArea;
            Left = wa.Left + (wa.Width - Width) / 2.0;
            Top = wa.Top + 16;
        }

        private void ClampToWorkArea()
        {
            if (double.IsNaN(Left) || double.IsNaN(Top)) return;
            Rect wa = SystemParameters.WorkArea;
            double w = Width;
            double h = ActualHeight > 0 ? ActualHeight : 80;
            Left = Math.Max(wa.Left + 4, Math.Min(Left, wa.Right - w - 4));
            Top = Math.Max(wa.Top + 4, Math.Min(Top, wa.Bottom - Math.Min(h, 60) - 4));
        }

        private void SetCollapsed(bool collapse)
        {
            if (_collapsed == collapse) return;
            bool wasLoaded = _loaded;
            double oldWidth = double.IsNaN(Width) ? ExpandedWidth : Width;
            double oldLeft = double.IsNaN(Left) ? 0 : Left;
            double oldCenter = oldLeft + oldWidth / 2.0;

            _collapsed = collapse;
            Width = collapse ? CollapsedWidth : ExpandedWidth;
            ExpandedBody.Visibility = collapse ? Visibility.Collapsed : Visibility.Visible;
            Header.Margin = collapse ? new Thickness(14, 9, 10, 9) : new Thickness(14, 9, 10, 0);
            CollapseButton.ToolTip = collapse
                ? "Expand Freefall (Ctrl+Alt+Space shows or hides it)"
                : "Collapse to a slim bar (Ctrl+Alt+Space shows or hides it)";
            System.Windows.Automation.AutomationProperties.SetName(CollapseButton, collapse ? "Expand" : "Minimize");
            CollapseGlyph.RenderTransformOrigin = new Point(0.5, 0.5);
            CollapseGlyph.RenderTransform = new RotateTransform(collapse ? 180 : 0);

            if (wasLoaded && oldWidth > 0)
            {
                Left = oldCenter - Width / 2.0;
                ClampToWorkArea();
            }
        }

        // ------------------------------------------------------------------
        // Input / mode
        // ------------------------------------------------------------------

        private void SetMode(bool live)
        {
            _liveMode = live;
            ModeDryButton.Background = live ? Brushes.Transparent : Frozen("#2BFFFFFF");
            ModeDryButton.Foreground = live ? Ink2 : Ink;
            ModeLiveButton.Background = live ? Frozen("#2EFFBB2E") : Brushes.Transparent;
            ModeLiveButton.Foreground = live ? Frozen("#FFFFC24D") : Ink2;
            ModeHint.Text = live
                ? "Runs on its own; asks only before risky steps."
                : "Plans every step and clicks nothing.";
            RunButton.ToolTip = live ? "Do the task (Enter)" : "Plan the task in dry run (Enter)";
            System.Windows.Automation.AutomationProperties.SetName(RunButton, live ? "Run task" : "Run dry run");
        }

        private void OnInputKeyDown(object sender, KeyEventArgs e)
        {
            if (e.Key == Key.Enter || e.Key == Key.Return)
            {
                e.Handled = true;
                OnRunPressed();
            }
        }

        private void OnRunPressed()
        {
            if (_runner.IsRunning) return;
            // Live runs start straight away: Freefall works on its own and the
            // CLI's safety gate stops for the user only on risky steps.
            StartTask(_liveMode);
        }

        private void StartTask(bool live)
        {
            if (_runner.IsRunning) return;
            string task = InputBox.Text.Trim();
            if (task.Length == 0) { InputBox.Focus(); return; }

            ResetRunUi(task, live);
            Shortcut shortcut = live ? Shortcuts.Match(task, Shortcuts.InstalledApps) : null;
            if (shortcut != null) { OpenShortcut(shortcut); return; }
            if (!_runner.Start(task, live, out string error))
            {
                _timer.Stop();
                SetInputEnabled(true);
                StopButton.Visibility = Visibility.Collapsed;
                HeaderStopButton.Visibility = Visibility.Collapsed;
                SetStatus("Error", Cutaway, false);
                ShowResultCard("Couldn't start Freefall", error ?? "Freefall could not be started.",
                    Cutaway, Frozen("#26FF5577"), "!", false);
                InputBox.Focus();
                return;
            }

            if (live)
            {
                // Keep out of the way while it works; expand again to ask
                // before a risky step, and show the result when it finishes.
                if (!_collapsed) SetCollapsed(true);
                _autoCollapsed = true;
            }
            InputBox.Text = "";
            InputBox.IsEnabled = false;
            RunButton.IsEnabled = false;
            ModeDryButton.IsEnabled = false;
            ModeLiveButton.IsEnabled = false;
        }

        // No model, screenshot or CLI: Explorer opens the target itself.
        private void OpenShortcut(Shortcut shortcut)
        {
            StopButton.Visibility = Visibility.Collapsed;
            HeaderStopButton.Visibility = Visibility.Collapsed;
            try
            {
                string explorer = System.IO.Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe");
                using (Process.Start(explorer, "\"" + shortcut.Target + "\"")) { }
                InputBox.Text = "";
                ShowResult(new ResultInfo { Status = "done", Summary = "Asked Windows to open " + shortcut.Name + "." });
            }
            catch (System.ComponentModel.Win32Exception ex)
            {
                _timer.Stop();
                SetStatus("Error", Cutaway, false);
                ShowResultCard("Couldn't open " + shortcut.Name, ex.Message, Cutaway, Frozen("#26FF5577"), "!", false);
            }
        }

        private void ResetRunUi(string task, bool live)
        {
            _runLive = live;
            _stopping = false;
            _confirmExpanded = false;
            _autoCollapsed = false;
            _resultShown = false;
            _pendingResult = null;
            _logPath = null;
            _lastStderr = null;
            _placeholderRow = null;
            _rows.Clear();
            FeedPanel.Children.Clear();

            ResultPanel.Visibility = Visibility.Collapsed;
            ConfirmPanel.Visibility = Visibility.Collapsed;
            ActivityPanel.Visibility = Visibility.Visible;

            TaskTitle.Text = task;
            TaskTimer.Text = "0:00";
            LogButton.Visibility = Visibility.Collapsed;
            StopButton.Visibility = Visibility.Visible;
            StopButton.IsEnabled = true;
            HeaderStopButton.Visibility = Visibility.Visible;
            HeaderStopButton.IsEnabled = true;

            _placeholderRow = AddNoteRow("Planning the first step\u2026");
            _startedUtc = DateTime.UtcNow;
            _timer.Start();
            SetStatus("Planning\u2026", Sky, false);
        }

        private void SetInputEnabled(bool enabled)
        {
            InputBox.IsEnabled = enabled;
            RunButton.IsEnabled = enabled;
            ModeDryButton.IsEnabled = enabled;
            ModeLiveButton.IsEnabled = enabled;
        }

        private void StopRun()
        {
            if (!_runner.IsRunning) return;
            _runner.RequestStop();
        }

        private void OnStopping()
        {
            _stopping = true;
            _confirmExpanded = false;
            ConfirmPanel.Visibility = Visibility.Collapsed;
            StopButton.IsEnabled = false;
            HeaderStopButton.IsEnabled = false;
            SetStatus("Stopping\u2026", Cutaway, false);
            AddNoteRow("Stop requested (Esc twice)");
        }

        // ------------------------------------------------------------------
        // CLI output
        // ------------------------------------------------------------------

        private void OnStdoutLine(string raw)
        {
            string s = CliText.StripStamp(raw ?? "").TrimEnd();
            if (s.Length == 0) return;

            if (s.StartsWith("[cursor] ", StringComparison.Ordinal))
            {
                _cursor.Show(s.Substring("[cursor] ".Length));
                return;
            }

            // Any line printed while a confirmation panel is up means the CLI
            // is no longer waiting on it (answered or timed out).
            if (ConfirmPanel.Visibility == Visibility.Visible)
            {
                ConfirmPanel.Visibility = Visibility.Collapsed;
                CollapseAfterConfirm();
                if (!_stopping) SetStatus("Working", Canopy, false);
            }

            if (s.StartsWith("cmd ", StringComparison.Ordinal))
            {
                Match m = Regex.Match(s, @"^cmd\s+(\d+\.\d+)\s+(.+)$");
                if (m.Success)
                {
                    AddCommandRow(m.Groups[1].Value, CliText.PrettyCommand(m.Groups[2].Value));
                    if (!_stopping) SetStatus("Working", Canopy, false);
                }
                return;
            }
            if (s.StartsWith("step ", StringComparison.Ordinal))
            {
                Match m = Regex.Match(s, @"^step\s+(\d+\.\d+)\s+not-run$");
                FeedRow row;
                if (m.Success && _rows.TryGetValue(m.Groups[1].Value, out row))
                {
                    row.Label.Text += " (not completed)";
                    row.Root.ToolTip = row.Label.Text;
                    MarkRowIncomplete(row);
                }
                return;
            }
            if (s.StartsWith("turn ", StringComparison.Ordinal))
            {
                MarkRowsDone();
                if (!_stopping) SetStatus("Planning\u2026", Sky, false);
                return;
            }
            if (s.StartsWith("task: ", StringComparison.Ordinal))
            {
                TaskTitle.Text = s.Substring(6).Trim();
                return;
            }
            if (s.StartsWith("result:", StringComparison.Ordinal))
            {
                ResultInfo info = CliText.ParseResult(s);
                if (info != null)
                {
                    _pendingResult = info;
                    ShowResult(info);
                }
                return;
            }
            if (s.StartsWith("why:", StringComparison.Ordinal))
            {
                if (_pendingResult != null)
                {
                    _pendingResult.Error = s.Substring(4).Trim();
                    if (_resultShown) ShowResult(_pendingResult);
                }
                return;
            }
            if (s.StartsWith("log: ", StringComparison.Ordinal))
            {
                _logPath = s.Substring(5).Trim();
                LogButton.Visibility = System.IO.File.Exists(_logPath) ? Visibility.Visible : Visibility.Collapsed;
                return;
            }
            if (s.StartsWith("warning:", StringComparison.Ordinal)
                || s.StartsWith("refusing", StringComparison.Ordinal)
                || s.StartsWith("no utterance", StringComparison.Ordinal)
                || s.StartsWith("nothing to do", StringComparison.Ordinal)
                || s.StartsWith("capture unavailable", StringComparison.Ordinal))
            {
                _placeholderRow = null;
                AddNoteRow(CliText.PrettyNote(s));
                return;
            }
            // Everything else (header, provider, capture, gate timings,
            // step_done probabilities, the timing table) is diagnostics.
        }

        private void OnStderrLine(string line)
        {
            string s = (line ?? "").Trim();
            if (s.Length > 0) _lastStderr = s;
        }

        private void OnConfirmRequested(ConfirmPrompt prompt)
        {
            if (_stopping) { _runner.Answer(false); return; }
            ConfirmCommand.Text = CliText.PrettyCommand(prompt.Command);
            ConfirmReason.Text = string.IsNullOrEmpty(prompt.Reason)
                ? "Freefall flagged this step as risky."
                : CliText.Sentence(prompt.Reason);
            ConfirmPanel.Visibility = Visibility.Visible;
            if (_collapsed)
            {
                // Popped out of the slim bar to ask; go back to it afterwards
                // unless the user is driving the window.
                if (_autoCollapsed) _confirmExpanded = true;
                SetCollapsed(false);
            }
            SetStatus("Needs you", Hold, true);
            try { System.Media.SystemSounds.Exclamation.Play(); } catch (Exception) { }
            Activate();
            // A stray Enter must not approve a command or lend the mouse.
            if (prompt.Command.StartsWith("shell ", StringComparison.Ordinal) || prompt.Reason.Contains("mouse"))
                DenyButton.Focus();
            else
                AllowButton.Focus();
            ConfirmPanel.BringIntoView();
        }

        private void AnswerConfirm(bool allow)
        {
            if (ConfirmPanel.Visibility != Visibility.Visible) return;
            ConfirmPanel.Visibility = Visibility.Collapsed;
            _runner.Answer(allow);
            AddNoteRow((allow ? "You allowed: " : "You denied: ") + ConfirmCommand.Text);
            if (!_stopping) SetStatus("Working", Canopy, false);
            FeedScroll.ScrollToEnd();
            CollapseAfterConfirm();
        }

        private void CollapseAfterConfirm()
        {
            if (!_confirmExpanded) return;
            _confirmExpanded = false;
            if (_autoCollapsed) SetCollapsed(true);
        }

        private void OnExited(int code)
        {
            _cursor.Remove();
            _timer.Stop();
            UpdateTimer();
            bool wasStopping = _stopping;
            _stopping = false;
            _confirmExpanded = false;
            ConfirmPanel.Visibility = Visibility.Collapsed;
            StopButton.Visibility = Visibility.Collapsed;
            HeaderStopButton.Visibility = Visibility.Collapsed;
            SetInputEnabled(true);

            if (!_resultShown)
            {
                if (_pendingResult != null)
                {
                    ShowResult(_pendingResult);
                }
                else if (wasStopping)
                {
                    SetStatus("Stopped", Cutaway, false);
                    ShowResultCard("Stopped", "Stopped before the task finished.", Cutaway, Frozen("#26FF5577"), "stop", false);
                }
                else if (code == 0)
                {
                    MarkRowsDone();
                    SetStatus("Done", Landed, false);
                    ShowResultCard("Done", "Task complete.", Landed, Frozen("#2638C98B"), "check", false);
                }
                else
                {
                    string detail = string.IsNullOrEmpty(_lastStderr)
                        ? "Freefall exited with code " + code + "."
                        : _lastStderr;
                    SetStatus("Error", Cutaway, false);
                    ShowResultCard("Couldn't finish", detail, Cutaway, Frozen("#26FF5577"), "!", false);
                }
            }

            if (_autoCollapsed)
            {
                _autoCollapsed = false;
                SetCollapsed(false);
            }
            if (IsVisible) InputBox.Focus();
        }

        private void UpdateTimer()
        {
            if (_startedUtc == default(DateTime)) return;
            TimeSpan elapsed = DateTime.UtcNow - _startedUtc;
            if (elapsed < TimeSpan.Zero) elapsed = TimeSpan.Zero;
            int hours = (int)elapsed.TotalHours;
            TaskTimer.Text = hours > 0
                ? string.Format("{0}:{1:00}:{2:00}", hours, elapsed.Minutes, elapsed.Seconds)
                : string.Format("{0}:{1:00}", elapsed.Minutes, elapsed.Seconds);
        }

        private void OpenLog()
        {
            if (string.IsNullOrEmpty(_logPath) || !System.IO.File.Exists(_logPath)) return;
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo("explorer.exe", "/select,\"" + _logPath + "\"");
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch (Exception) { }
        }

        // ------------------------------------------------------------------
        // Status + result rendering
        // ------------------------------------------------------------------

        private void SetStatus(string text, Brush color, bool pulse)
        {
            StatusText.Text = text;
            StatusDot.Fill = color;
            StatusDot.Opacity = 1.0;
            if (pulse)
            {
                if (!_pulsing) { _pulseTimer.Start(); _pulsing = true; }
            }
            else if (_pulsing)
            {
                _pulseTimer.Stop();
                _pulsing = false;
            }
        }

        private void ShowResult(ResultInfo info)
        {
            _resultShown = true;
            _timer.Stop();
            UpdateTimer();
            RemovePlaceholder();

            string status = (info.Status ?? "").ToLowerInvariant();
            if (status == "stopped") MarkRowsStopped();
            else MarkRowsDone();
            string title;
            string summary;
            string why;
            Brush color;
            Brush soft;
            string glyph;
            string dotText;
            Brush dotBrush;

            switch (status)
            {
                case "done":
                    title = _runLive ? "Done" : "Dry run finished";
                    summary = NonEmpty(info.Summary, _runLive ? "Task complete." : "Freefall walked through the plan without touching your computer.");
                    why = info.Error ?? "";
                    color = Landed; soft = Frozen("#2638C98B"); glyph = "check";
                    dotText = "Done"; dotBrush = Landed;
                    break;
                case "unverified":
                    if (_runLive)
                    {
                        title = "Not verified";
                        summary = NonEmpty(info.Summary, "Freefall finished its steps but couldn't confirm they worked.");
                        why = NonEmpty(info.Error, "The last screenshot didn't show the claimed result. Check the app before relying on it.");
                        color = Hold; soft = Frozen("#26FFBB2E"); glyph = "!";
                        dotText = "Not verified"; dotBrush = Hold;
                    }
                    else
                    {
                        title = "Dry-run plan ready";
                        summary = NonEmpty(info.Summary, "Freefall planned the steps.");
                        why = "Nothing was clicked or typed. " + (info.Error ?? "");
                        why = why.Trim();
                        color = Canopy; soft = Frozen("#26FF7246"); glyph = "check";
                        dotText = "Plan ready"; dotBrush = Canopy;
                    }
                    break;
                case "stopped":
                    title = "Stopped";
                    summary = info.Summary != null && info.Summary.Length > 0 && !string.Equals(info.Summary, "stopped", StringComparison.OrdinalIgnoreCase)
                        ? info.Summary
                        : "Stopped before the task finished.";
                    why = info.Error ?? "";
                    color = Cutaway; soft = Frozen("#26FF5577"); glyph = "stop";
                    dotText = "Stopped"; dotBrush = Cutaway;
                    break;
                case "asked":
                    title = "Freefall has a question";
                    summary = NonEmpty(info.Summary, "Freefall needs an answer before it can continue.");
                    why = info.Error ?? "";
                    color = Hold; soft = Frozen("#26FFBB2E"); glyph = "?";
                    dotText = "Needs you"; dotBrush = Hold;
                    break;
                case "max_turns":
                    title = "Turn limit reached";
                    summary = NonEmpty(info.Summary, "Freefall used all its turns before the task was finished.");
                    why = info.Error ?? "";
                    color = Hold; soft = Frozen("#26FFBB2E"); glyph = "!";
                    dotText = "Turn limit"; dotBrush = Hold;
                    break;
                default:
                    title = "Couldn't finish";
                    summary = NonEmpty(info.Summary, "The task ended with status \"" + info.Status + "\".");
                    why = info.Error ?? "";
                    color = Cutaway; soft = Frozen("#26FF5577"); glyph = "!";
                    dotText = "Error"; dotBrush = Cutaway;
                    break;
            }

            SetStatus(dotText, dotBrush, false);
            ShowResultCard(title, summary, color, soft, glyph, true, why);
        }

        private void ShowResultCard(string title, string summary, Brush color, Brush soft, string glyph, bool showWhy, string why = "")
        {
            RemovePlaceholder();
            ResultPanel.Visibility = Visibility.Visible;
            ResultTitle.Text = title;
            ResultSummary.Text = summary ?? "";
            ResultSummary.Visibility = string.IsNullOrEmpty(summary) ? Visibility.Collapsed : Visibility.Visible;
            ResultWhy.Text = why ?? "";
            ResultWhy.Visibility = showWhy && !string.IsNullOrEmpty(why) ? Visibility.Visible : Visibility.Collapsed;
            ResultIconBack.Background = soft;
            SetResultGlyph(glyph, color);
            ResultPanel.BringIntoView();
        }

        private void SetResultGlyph(string glyph, Brush color)
        {
            ResultGlyph.Stroke = color;
            ResultGlyph.Fill = null;
            ResultGlyph.StrokeThickness = 2.4;
            switch (glyph)
            {
                case "check":
                    ResultGlyph.Data = CheckGeometry;
                    break;
                case "stop":
                    ResultGlyph.Data = StopGeometry;
                    ResultGlyph.Fill = color;
                    ResultGlyph.StrokeThickness = 1.6;
                    break;
                case "?":
                    ResultGlyph.StrokeThickness = 2.2;
                    ResultGlyph.Data = Geometry.Parse("M4.2,5.6 C4.2,1.4 12.6,1.4 12.6,5.6 C12.6,8.4 8.4,8.6 8.4,11.9 M8.4,15.5 L8.4,16.3");
                    break;
                default:
                    ResultGlyph.Data = BangGeometry;
                    break;
            }
        }

        private static string NonEmpty(string value, string fallback)
        {
            return string.IsNullOrEmpty(value) || value.Trim().Length == 0 ? fallback : value.Trim();
        }

        // ------------------------------------------------------------------
        // Feed rows
        // ------------------------------------------------------------------

        private sealed class FeedRow
        {
            public Grid Root;
            public Ellipse Back;
            public Ellipse Dot;
            public Path Glyph;
            public TextBlock Label;
            public bool IsNote;
            public bool Done;
        }

        private FeedRow CreateRow(string label, bool note)
        {
            Grid grid = new Grid { Margin = new Thickness(0, 0, 0, 6), ToolTip = label };
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(20) });
            grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

            Grid icon = new Grid
            {
                Width = 16,
                Height = 16,
                VerticalAlignment = VerticalAlignment.Top,
                Margin = new Thickness(0, 2, 0, 0)
            };

            FeedRow row = new FeedRow();
            row.Root = grid;
            row.IsNote = note;

            Ellipse back = new Ellipse { Width = 16, Height = 16, Fill = note ? Brushes.Transparent : Frozen("#1AFFFFFF") };
            Ellipse dot = new Ellipse
            {
                Width = note ? 5 : 6,
                Height = note ? 5 : 6,
                Fill = note ? Ink3 : Canopy,
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center
            };
            Path glyph = new Path
            {
                Data = CheckGeometry,
                Stroke = Landed,
                StrokeThickness = 2.0,
                StrokeStartLineCap = PenLineCap.Round,
                StrokeEndLineCap = PenLineCap.Round,
                StrokeLineJoin = PenLineJoin.Round,
                Stretch = Stretch.Uniform,
                Width = 10,
                Height = 10,
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
                Visibility = Visibility.Collapsed
            };
            icon.Children.Add(back);
            icon.Children.Add(dot);
            icon.Children.Add(glyph);

            TextBlock text = new TextBlock
            {
                Text = label,
                FontSize = note ? 11.5 : 12.5,
                Foreground = note ? Ink2 : Ink,
                VerticalAlignment = VerticalAlignment.Center,
                TextTrimming = TextTrimming.CharacterEllipsis,
                TextWrapping = TextWrapping.NoWrap
            };
            Grid.SetColumn(text, 1);

            grid.Children.Add(icon);
            grid.Children.Add(text);

            row.Back = back;
            row.Dot = dot;
            row.Glyph = glyph;
            row.Label = text;
            return row;
        }

        private FeedRow AddNoteRow(string label)
        {
            FeedRow row = CreateRow(label, true);
            FeedPanel.Children.Add(row.Root);
            // Notes are not steps: keep them out of _rows so MarkRowsDone skips them.
            ScrollFeed();
            return row;
        }

        private void RemovePlaceholder()
        {
            if (_placeholderRow == null) return;
            FeedPanel.Children.Remove(_placeholderRow.Root);
            _placeholderRow = null;
        }

        private void AddCommandRow(string id, string label)
        {
            RemovePlaceholder();
            FeedRow row = CreateRow(label, false);
            _rows[id] = row;
            FeedPanel.Children.Add(row.Root);
            ScrollFeed();
        }

        private void ScrollFeed()
        {
            FeedScroll.UpdateLayout();
            FeedScroll.ScrollToEnd();
        }

        private void MarkRowsDone()
        {
            foreach (FeedRow row in _rows.Values)
            {
                if (row.Done) continue;
                row.Done = true;
                row.Dot.Visibility = Visibility.Collapsed;
                row.Back.Fill = Frozen("#2638C98B");
                row.Glyph.Data = CheckGeometry;
                row.Glyph.Stroke = Landed;
                row.Glyph.Fill = null;
                row.Glyph.StrokeThickness = 2.0;
                row.Glyph.Width = 10;
                row.Glyph.Height = 10;
                row.Glyph.Visibility = Visibility.Visible;
            }
        }

        /// <summary>Pending steps when a run was stopped may not have run: mark them red, not green.</summary>
        private void MarkRowsStopped()
        {
            foreach (FeedRow row in _rows.Values)
            {
                if (!row.Done) MarkRowIncomplete(row);
            }
        }

        private static void MarkRowIncomplete(FeedRow row)
        {
            row.Done = true;
            row.Dot.Visibility = Visibility.Collapsed;
            row.Back.Fill = Frozen("#26FF5577");
            row.Glyph.Data = StopGeometry;
            row.Glyph.Stroke = Cutaway;
            row.Glyph.Fill = Cutaway;
            row.Glyph.StrokeThickness = 1.2;
            row.Glyph.Width = 8;
            row.Glyph.Height = 8;
            row.Glyph.Visibility = Visibility.Visible;
        }
    }
}
