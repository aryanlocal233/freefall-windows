// Plain "open X" requests the widget does itself, with no model, screenshot or
// CLI. Only three kinds of target: the user's own folders, apps Windows already
// lists as installed, and a fixed list of sites. Text the user types is only
// ever compared with those names, never passed on as a command.

using System;
using System.Collections.Generic;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

namespace FreefallWidget
{
    public sealed class Shortcut
    {
        public string Name = "";
        /// <summary>What Explorer is asked to open.</summary>
        public string Target = "";
    }

    public static class Shortcuts
    {
        private static readonly Regex Request = new Regex(
            @"^\s*(?:please\s+)?(?:open|launch)\s+(?:(?:my|the)\s+)?(?<name>.+?)(?:\s+(?<kind>folder|app|website|site))?\s*[.!]?\s*$",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        private static readonly Dictionary<string, string> Folders = Table(
            "downloads", "shell:Downloads", "documents", "shell:Personal", "desktop", "shell:Desktop",
            "pictures", "shell:My Pictures", "photos folder", "shell:My Pictures", "music", "shell:My Music",
            "videos", "shell:My Video", "recycle bin", "shell:RecycleBinFolder", "this pc", "shell:MyComputerFolder");

        private static readonly Dictionary<string, string> Sites = Table(
            "youtube", "https://www.youtube.com", "yt", "https://www.youtube.com",
            "google", "https://www.google.com", "gmail", "https://mail.google.com",
            "github", "https://github.com", "chatgpt", "https://chatgpt.com",
            "whatsapp web", "https://web.whatsapp.com");

        // What people call an app, and the name Windows lists it under.
        private static readonly Dictionary<string, string> Aliases = Table(
            "chrome", "google chrome", "vs code", "visual studio code", "vscode", "visual studio code",
            "explorer", "file explorer", "edge", "microsoft edge", "cmd", "command prompt");

        private static Dictionary<string, string> Table(params string[] pairs)
        {
            var table = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            for (int i = 0; i + 1 < pairs.Length; i += 2) table[pairs[i]] = pairs[i + 1];
            return table;
        }

        /// <summary>The shortcut for a request, or null to hand it to the model.
        /// <paramref name="apps"/> lists installed apps as (name, id).</summary>
        public static Shortcut Match(string task, Func<IEnumerable<KeyValuePair<string, string>>> apps)
        {
            Match m = Request.Match(task ?? "");
            if (!m.Success) return null;
            string name = m.Groups["name"].Value;
            string kind = m.Groups["kind"].Value.ToLowerInvariant();
            string target;
            if ((kind == "" || kind == "folder") && Folders.TryGetValue(name, out target))
                return new Shortcut { Name = name, Target = target };
            if (kind == "folder") return null;

            if (kind == "" || kind == "app")
            {
                string alias;
                string wanted = Aliases.TryGetValue(name, out alias) ? alias : name;
                foreach (var app in apps())
                {
                    if (string.Equals(app.Key, wanted, StringComparison.OrdinalIgnoreCase)
                        && app.Key.IndexOf("uninstall", StringComparison.OrdinalIgnoreCase) < 0)
                        return new Shortcut { Name = app.Key, Target = "shell:AppsFolder\\" + app.Value };
                }
            }
            if (kind != "app" && Sites.TryGetValue(name, out target))
                return new Shortcut { Name = name, Target = target };
            return null;
        }

        /// <summary>The apps in the Start menu's own list, Store apps included.
        /// Empty if Windows cannot list them: the model handles the request.</summary>
        public static IEnumerable<KeyValuePair<string, string>> InstalledApps()
        {
            var found = new List<KeyValuePair<string, string>>();
            try
            {
                object shell = Activator.CreateInstance(Type.GetTypeFromProgID("Shell.Application", true));
                object folder = Get(shell, "NameSpace", BindingFlags.InvokeMethod, "shell:AppsFolder");
                object items = Get(folder, "Items", BindingFlags.InvokeMethod);
                int count = (int)Get(items, "Count", BindingFlags.GetProperty);
                for (int i = 0; i < count; i++)
                {
                    object item = Get(items, "Item", BindingFlags.InvokeMethod, i);
                    found.Add(new KeyValuePair<string, string>(
                        (string)Get(item, "Name", BindingFlags.GetProperty),
                        (string)Get(item, "Path", BindingFlags.GetProperty)));
                }
            }
            catch (COMException) { }
            catch (TargetInvocationException) { }
            return found;
        }

        private static object Get(object on, string member, BindingFlags kind, params object[] args)
        {
            return on.GetType().InvokeMember(member, kind, null, on, args);
        }
    }
}
