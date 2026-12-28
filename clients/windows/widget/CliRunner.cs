// Runs the Freefall Python CLI ("freefall run") as a hidden child process and
// turns its output into UI events. No third-party dependencies: .NET Framework
// 4.8 (built into Windows 10 and 11) and the Freefall CLI are all it needs.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Threading;

namespace FreefallWidget
{
    public sealed class Backend
    {
        public string Python;
        public string WorkingDirectory;
        public bool Installed;
    }

    public sealed class ConfirmPrompt
    {
        public string Command = "";
        public string Reason = "";
        public string Raw = "";
    }

    public sealed class ResultInfo
    {
        public string Status = "";
        public string Summary = "";
        public string Error = "";
        public int Turns;
        public int Commands;
    }

    /// <summary>Pure text helpers, shared with --selftest.</summary>
    public static class CliText
    {
        private static readonly Regex FolderRequest = new Regex(
            @"^\s*(?:please\s+)?open\s+(?:(?:my|the)\s+)?(downloads|documents|desktop)(?:\s+folder)?\s*[.!]?\s*$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        /// <summary>The Explorer address for a request that only opens one of
        /// the user's own folders, or null. A fixed list: nothing the user
        /// types is passed to Explorer, and anything longer goes to the model.</summary>
        public static string FolderShortcut(string task)
        {
            Match m = FolderRequest.Match(task ?? "");
            if (!m.Success) return null;
            switch (m.Groups[1].Value.ToLowerInvariant())
            {
                case "downloads": return "shell:Downloads";
                case "documents": return "shell:Personal";
                default: return "shell:Desktop";
            }
        }

        private static readonly Regex Stamp = new Regex(@"^\[\s*\d+(?:\.\d+)?\]\s?", RegexOptions.Compiled);
        private static readonly Regex ResultRest = new Regex(
            @"^after\s+(?<turns>\d+)\s+turn\(s\),\s*(?<cmds>\d+)\s+command\(s\)(?:\s*[;:]\s*(?:model claimed:\s*)?(?<summary>.*))?$",
            RegexOptions.Compiled | RegexOptions.Singleline);
        private static readonly Dictionary<string, string> KeyNames = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            { "win", "Win" }, { "cmd", "Win" }, { "control", "Ctrl" }, { "ctrl", "Ctrl" }, { "alt", "Alt" },
            { "shift", "Shift" }, { "return", "Enter" }, { "enter", "Enter" }, { "escape", "Esc" }, { "esc", "Esc" },
            { "delete", "Delete" }, { "backspace", "Backspace" }, { "tab", "Tab" }, { "space", "Space" },
            { "up", "Up" }, { "down", "Down" }, { "left", "Left" }, { "right", "Right" }, { "home", "Home" },
            { "end", "End" }, { "pageup", "Page Up" }, { "pagedown", "Page Down" }, { "insert", "Insert" },
            { "printscreen", "Print Screen" }, { "capslock", "Caps Lock" }
        };

        /// <summary>Removes the CLI's leading "[  1.234] " clock stamp, if present.</summary>
        public static string StripStamp(string line)
        {
            if (line == null) return "";
            return Stamp.Replace(line, "", 1);
        }

        /// <summary>Parses "result: unverified after 2 turn(s), 5 command(s); model claimed: ...".</summary>
        public static ResultInfo ParseResult(string message)
        {
            if (message == null) return null;
            string s = StripStamp(message).Trim();
            if (!s.StartsWith("result:", StringComparison.Ordinal)) return null;
            s = s.Substring("result:".Length).Trim();
            Match m = Regex.Match(s, @"^(?<status>[a-z_]+)\s*(?<rest>.*)$", RegexOptions.Singleline);
            if (!m.Success) return null;
            ResultInfo info = new ResultInfo();
            info.Status = m.Groups["status"].Value;
            string rest = m.Groups["rest"].Value.Trim();
            Match r = ResultRest.Match(rest);
            if (r.Success)
            {
                info.Turns = int.Parse(r.Groups["turns"].Value, CultureInfo.InvariantCulture);
                info.Commands = int.Parse(r.Groups["cmds"].Value, CultureInfo.InvariantCulture);
                info.Summary = r.Groups["summary"].Success ? r.Groups["summary"].Value.Trim() : "";
            }
            else
            {
                info.Summary = rest;
            }
            return info;
        }

        /// <summary>Upper-cases the first letter of a CLI reason for display.</summary>
        public static string Sentence(string s)
        {
            s = (s ?? "").Trim();
            if (s.Length == 0) return "";
            return char.ToUpperInvariant(s[0]) + s.Substring(1);
        }

        /// <summary>A CLI warning/info line as a short feed note.</summary>
        public static string PrettyNote(string s)
        {
            s = (s ?? "").Trim();
            if (s.StartsWith("warning:", StringComparison.OrdinalIgnoreCase))
                return "Note: " + s.Substring("warning:".Length).Trim();
            return Sentence(s);
        }

        private static string PrettyKey(string token)
        {
            token = token.Trim();
            if (token.Length == 1) return token.ToUpperInvariant();
            string mapped;
            if (KeyNames.TryGetValue(token, out mapped)) return mapped;
            if (token.StartsWith("f") && token.Length <= 3) return token.ToUpperInvariant();
            return token.Length > 0 ? char.ToUpperInvariant(token[0]) + token.Substring(1) : token;
        }

        /// <summary>A command line as a short, readable UI label (never the raw log line).</summary>
        public static string PrettyCommand(string command)
        {
            if (string.IsNullOrEmpty(command)) return "";
            string c = command.Trim();
            string rest;
            if (c == "done" || c.StartsWith("done ", StringComparison.Ordinal))
            {
                rest = c.Length > 4 ? c.Substring(4).Trim() : "";
                return rest.Length == 0 ? "Done" : "Done \u2014 " + rest;
            }
            if (c.StartsWith("press ", StringComparison.Ordinal))
            {
                rest = c.Substring(6).Trim();
                string[] parts = rest.Split('+');
                for (int i = 0; i < parts.Length; i++) parts[i] = PrettyKey(parts[i]);
                return "Press " + string.Join("+", parts);
            }
            if (c == "press") return "Press";
            if (c.StartsWith("type ", StringComparison.Ordinal)) return "Type " + c.Substring(5).Trim();
            if (c.StartsWith("click ", StringComparison.Ordinal))
            {
                string[] xy = c.Substring(6).Trim().Split(new[] { ' ', ',' }, StringSplitOptions.RemoveEmptyEntries);
                return xy.Length >= 2 ? "Click " + xy[0] + ", " + xy[1] : "Click " + c.Substring(6).Trim();
            }
            if (c.StartsWith("double ", StringComparison.Ordinal))
            {
                string[] xy = c.Substring(7).Trim().Split(new[] { ' ', ',' }, StringSplitOptions.RemoveEmptyEntries);
                return xy.Length >= 2 ? "Double-click " + xy[0] + ", " + xy[1] : "Double-click " + c.Substring(7).Trim();
            }
            if (c.StartsWith("scroll ", StringComparison.Ordinal)) return "Scroll " + c.Substring(7).Trim();
            if (c.StartsWith("wait ", StringComparison.Ordinal))
            {
                double ms;
                if (double.TryParse(c.Substring(5).Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out ms))
                    return "Wait " + (ms / 1000.0).ToString("0.#", CultureInfo.InvariantCulture) + "s";
                return "Wait " + c.Substring(5).Trim();
            }
            if (c.StartsWith("open ", StringComparison.Ordinal)) return "Open " + c.Substring(5).Trim();
            if (c.StartsWith("focus ", StringComparison.Ordinal)) return "Focus " + c.Substring(6).Trim();
            if (c.StartsWith("launch ", StringComparison.Ordinal)) return "Launch " + c.Substring(7).Trim();
            if (c.StartsWith("point ", StringComparison.Ordinal)) return "Point " + c.Substring(6).Trim();
            return c.Length > 0 ? char.ToUpperInvariant(c[0]) + c.Substring(1) : c;
        }
    }

    /// <summary>
    /// Splits a stream of child stdout into lines and complete [confirm] prompts.
    /// The CLI writes a confirmation prompt without a trailing newline and then
    /// blocks on input, so waiting for ReadLine would deadlock.
    /// </summary>
    public sealed class OutputDecoder
    {
        public static readonly Regex ConfirmRegex = new Regex(
            @"\[confirm\]\s+(?<body>[^\r\n]*?)\s+Run it\?\s+\[y/N\] ?", RegexOptions.Compiled);
        private static readonly Regex ConfirmBody = new Regex(
            @"^(?<cmd>.*?)\s{2,}\((?<reason>.*)\)\.?\s*$", RegexOptions.Compiled | RegexOptions.Singleline);

        private readonly StringBuilder _pending = new StringBuilder();
        private readonly Action<string> _line;
        private readonly Action<ConfirmPrompt> _confirm;

        public OutputDecoder(Action<string> onLine, Action<ConfirmPrompt> onConfirm)
        {
            _line = onLine;
            _confirm = onConfirm;
        }

        public static ConfirmPrompt ParseConfirm(string body)
        {
            ConfirmPrompt prompt = new ConfirmPrompt();
            prompt.Raw = (body ?? "").Trim();
            Match m = ConfirmBody.Match(prompt.Raw);
            if (m.Success)
            {
                prompt.Command = m.Groups["cmd"].Value.Trim();
                prompt.Reason = m.Groups["reason"].Value.Trim();
            }
            else
            {
                prompt.Command = prompt.Raw;
                prompt.Reason = "";
            }
            return prompt;
        }

        public void Feed(string chunk)
        {
            if (string.IsNullOrEmpty(chunk)) return;
            _pending.Append(chunk);
            Drain();
        }

        /// <summary>The stream ended: deliver whatever is left (even without a newline).</summary>
        public void Flush()
        {
            if (_pending.Length == 0) return;
            Match pm = ConfirmRegex.Match(_pending.ToString());
            if (pm.Success && pm.Index == 0)
            {
                _pending.Remove(0, pm.Length);
                ConfirmPrompt cp = ParseConfirm(pm.Groups["body"].Value);
                _confirm(cp);
                Drain();
                return;
            }
            string rest = _pending.ToString().TrimEnd('\r', '\n');
            _pending.Length = 0;
            if (rest.Length > 0) _line(rest);
        }

        private void Drain()
        {
            while (true)
            {
                if (_pending.Length == 0) return;
                string s = _pending.ToString();
                Match pm = ConfirmRegex.Match(s);
                int nl = s.IndexOf('\n');
                if (nl >= 0 && (pm == null || !pm.Success || nl < pm.Index))
                {
                    string line = s.Substring(0, nl).TrimEnd('\r');
                    _pending.Remove(0, nl + 1);
                    _line(line);
                    continue;
                }
                if (pm != null && pm.Success)
                {
                    if (pm.Index > 0)
                    {
                        string before = s.Substring(0, pm.Index).TrimEnd('\r');
                        if (before.Trim().Length > 0) _line(before);
                    }
                    _pending.Remove(0, pm.Index + pm.Length);
                    ConfirmPrompt cp = ParseConfirm(pm.Groups["body"].Value);
                    _confirm(cp);
                    continue;
                }
                return;
            }
        }
    }

    public sealed class CliRunner
    {
        private const byte VK_ESCAPE = 0x1B;
        private const uint KEYEVENTF_KEYUP = 0x0002;

        [DllImport("user32.dll")]
        private static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

        private readonly Dispatcher _ui;
        private readonly object _stdinLock = new object();
        private Process _process;
        private Thread _outThread;
        private Thread _errThread;
        private Thread _waitThread;
        private Thread _stopWatchThread;
        private volatile bool _stopping;
        private bool _active;

        public event Action<string> StdoutLine;
        public event Action<string> StderrLine;
        public event Action<ConfirmPrompt> ConfirmRequested;
        public event Action<int> Exited;
        public event Action StoppingNotice;

        public CliRunner(Dispatcher ui)
        {
            _ui = ui;
        }

        public bool IsRunning { get { return _active; } }
        public bool IsStopping { get { return _stopping; } }
        public Backend Backend { get; private set; }

        /// <summary>
        /// Finds the Python + Freefall CLI to run: the installed layout
        /// (bin\freefall-widget.exe + ..\brain\python\python.exe), FREEFALL_WIDGET_PYTHON,
        /// or a checkout (a parent folder holding .venv\Scripts\python.exe and src\freefall).
        /// </summary>
        public static Backend ResolveBackend()
        {
            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            string overridePython = Environment.GetEnvironmentVariable("FREEFALL_WIDGET_PYTHON");
            if (!string.IsNullOrEmpty(overridePython) && File.Exists(overridePython))
            {
                // An explicit Python (tests/dev): prefer a checkout root if we can find one.
                string checkout = FindCheckout(exeDir) ?? FindCheckout(Environment.CurrentDirectory);
                if (checkout != null)
                    return new Backend { Python = overridePython, WorkingDirectory = checkout, Installed = false };
                return new Backend { Python = overridePython, WorkingDirectory = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), Installed = true };
            }

            try
            {
                DirectoryInfo root = Directory.GetParent(exeDir);
                if (root != null)
                {
                    string bundled = Path.Combine(root.FullName, "brain", "python", "python.exe");
                    string package = Path.Combine(root.FullName, "brain", "python", "Lib", "site-packages", "freefall", "__init__.py");
                    if (File.Exists(bundled) && File.Exists(package))
                    {
                        // Program Files is read-only for the relative "runs" log folder; the profile is not.
                        return new Backend { Python = bundled, WorkingDirectory = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), Installed = true };
                    }
                }
            }
            catch (Exception) { }

            string found = FindCheckout(exeDir) ?? FindCheckout(Environment.CurrentDirectory);
            if (found != null)
            {
                string py = Path.Combine(found, ".venv", "Scripts", "python.exe");
                if (File.Exists(py))
                    return new Backend { Python = py, WorkingDirectory = found, Installed = false };
            }
            return null;
        }

        private static string FindCheckout(string start)
        {
            if (string.IsNullOrEmpty(start)) return null;
            try
            {
                DirectoryInfo dir = new DirectoryInfo(start);
                for (int i = 0; i < 10 && dir != null; i++, dir = dir.Parent)
                {
                    if (File.Exists(Path.Combine(dir.FullName, ".venv", "Scripts", "python.exe"))
                        && File.Exists(Path.Combine(dir.FullName, "src", "freefall", "cli.py")))
                        return dir.FullName;
                }
            }
            catch (Exception) { }
            return null;
        }

        /// <summary>Quotes one argument with the CommandLineToArgvW / MSVC rules.</summary>
        public static string QuoteArgument(string arg)
        {
            if (arg == null) arg = "";
            StringBuilder sb = new StringBuilder();
            sb.Append('"');
            int backslashes = 0;
            foreach (char c in arg)
            {
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    sb.Append('\\', backslashes * 2 + 1);
                    backslashes = 0;
                    sb.Append('"');
                }
                else
                {
                    if (backslashes > 0)
                    {
                        sb.Append('\\', backslashes);
                        backslashes = 0;
                    }
                    sb.Append(c);
                }
            }
            if (backslashes > 0) sb.Append('\\', backslashes * 2);
            sb.Append('"');
            return sb.ToString();
        }

        public static string BuildArguments(string task, bool live, bool quiet)
        {
            StringBuilder sb = new StringBuilder();
            sb.Append("-I -B -m freefall.cli run ");
            if (quiet) sb.Append("--quiet ");
            sb.Append(QuoteArgument("--text=" + (task ?? "")));
            if (live) sb.Append(" --live --yes-live");
            return sb.ToString();
        }

        /// <summary>Starts one task. Returns false and sets error when Python/CLI cannot start.</summary>
        public bool Start(string task, bool live, out string error)
        {
            error = null;
            if (_active) { error = "A task is already running."; return false; }
            Backend backend = ResolveBackend();
            if (backend == null)
            {
                error = "Couldn't find the Freefall CLI or its Python. Run the widget from the Freefall checkout (with .venv), from the installed app, or set FREEFALL_WIDGET_PYTHON to a Python with Freefall installed.";
                return false;
            }
            Backend = backend;
            _stopping = false;
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = backend.Python;
                psi.Arguments = BuildArguments(task, live, true);
                psi.WorkingDirectory = backend.WorkingDirectory;
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.RedirectStandardInput = true;
                psi.RedirectStandardOutput = true;
                psi.RedirectStandardError = true;
                psi.StandardOutputEncoding = Encoding.UTF8;
                psi.StandardErrorEncoding = Encoding.UTF8;
                psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";

                Process p = new Process();
                p.StartInfo = psi;
                if (!p.Start())
                {
                    error = "Freefall could not be started.";
                    return false;
                }
                try { p.StandardInput.AutoFlush = true; } catch (Exception) { }
                _process = p;
                _active = true;

                Process proc = p;
                _outThread = StartThread(delegate { ReadOutput(proc); }, "freefall-widget-out");
                _errThread = StartThread(delegate { ReadError(proc); }, "freefall-widget-err");
                _waitThread = StartThread(delegate { WaitForExit(proc); }, "freefall-widget-wait");
                return true;
            }
            catch (Exception ex)
            {
                error = "Couldn't start Freefall: " + ex.Message;
                _process = null;
                _active = false;
                return false;
            }
        }

        private static Thread StartThread(ThreadStart body, string name)
        {
            Thread t = new Thread(body);
            t.IsBackground = true;
            t.Name = name;
            t.Start();
            return t;
        }

        private void ReadOutput(Process proc)
        {
            OutputDecoder decoder = new OutputDecoder(
                delegate(string line) { Post(delegate { if (StdoutLine != null) StdoutLine(line); }); },
                delegate(ConfirmPrompt prompt) { Post(delegate { if (ConfirmRequested != null) ConfirmRequested(prompt); }); });
            char[] buf = new char[512];
            try
            {
                StreamReader reader = proc.StandardOutput;
                while (true)
                {
                    int n = reader.Read(buf, 0, buf.Length);
                    if (n <= 0) break;
                    decoder.Feed(new string(buf, 0, n));
                }
            }
            catch (Exception) { }
            try { decoder.Flush(); } catch (Exception) { }
        }

        private void ReadError(Process proc)
        {
            StringBuilder pending = new StringBuilder();
            char[] buf = new char[512];
            try
            {
                StreamReader reader = proc.StandardError;
                while (true)
                {
                    int n = reader.Read(buf, 0, buf.Length);
                    if (n <= 0) break;
                    for (int i = 0; i < n; i++)
                    {
                        char c = buf[i];
                        if (c == '\n')
                        {
                            string line = pending.ToString().TrimEnd('\r');
                            pending.Length = 0;
                            if (line.Length > 0) { string copy = line; Post(delegate { if (StderrLine != null) StderrLine(copy); }); }
                        }
                        else
                        {
                            pending.Append(c);
                        }
                    }
                }
                if (pending.Length > 0)
                {
                    string line = pending.ToString().TrimEnd('\r');
                    Post(delegate { if (StderrLine != null) StderrLine(line); });
                }
            }
            catch (Exception) { }
        }

        private void WaitForExit(Process proc)
        {
            int code = -1;
            try
            {
                proc.WaitForExit();
                code = proc.ExitCode;
            }
            catch (Exception) { }
            try { if (_outThread != null) _outThread.Join(2000); } catch (Exception) { }
            try { if (_errThread != null) _errThread.Join(2000); } catch (Exception) { }
            Post(delegate
            {
                _active = false;
                if (Exited != null) Exited(code);
            });
        }

        private void Post(Action action)
        {
            try
            {
                if (_ui == null || _ui.CheckAccess()) action();
                else _ui.BeginInvoke(action);
            }
            catch (Exception) { }
        }

        /// <summary>Answers a [confirm] prompt the CLI is blocked on.</summary>
        public void Answer(bool allow)
        {
            Process p = _process;
            if (p == null) return;
            lock (_stdinLock)
            {
                try
                {
                    p.StandardInput.WriteLine(allow ? "y" : "n");
                    p.StandardInput.Flush();
                }
                catch (Exception) { }
            }
        }

        /// <summary>
        /// Stops the running task the way the user would: Esc twice (the brain
        /// releases held keys and exits cleanly). If it has not exited after a
        /// few seconds, the child is killed so nothing is left running.
        /// </summary>
        public void RequestStop()
        {
            Process p = _process;
            if (p == null || !_active || _stopping) return;
            _stopping = true;
            if (StoppingNotice != null) Post(delegate { if (StoppingNotice != null) StoppingNotice(); });
            // If a confirmation prompt is waiting, deny it first so the brain returns.
            Answer(false);
            Thread t = StartThread(delegate
            {
                try
                {
                    SendEscapeTwice();
                    if (!p.WaitForExit(4000))
                    {
                        try { if (!p.HasExited) p.Kill(); } catch (Exception) { }
                    }
                }
                catch (Exception) { }
            }, "freefall-widget-stop");
            _stopWatchThread = t;
        }

        /// <summary>Synchronous best-effort stop used while the app exits.</summary>
        public void StopAndWait(int milliseconds)
        {
            Process p = _process;
            if (p == null) return;
            if (_active && !_stopping)
            {
                _stopping = true;
                Answer(false);
                try { SendEscapeTwice(); } catch (Exception) { }
            }
            try
            {
                if (!p.WaitForExit(milliseconds))
                {
                    try { if (!p.HasExited) p.Kill(); } catch (Exception) { }
                    p.WaitForExit(1000);
                }
            }
            catch (Exception) { }
        }

        public static void SendEscapeTwice()
        {
            for (int i = 0; i < 2; i++)
            {
                keybd_event(VK_ESCAPE, 0, 0, UIntPtr.Zero);
                keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
                if (i == 0) Thread.Sleep(160);
            }
        }
    }
}
