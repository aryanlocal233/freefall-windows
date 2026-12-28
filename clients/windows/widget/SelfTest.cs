// --selftest: dependency-free checks of the widget's parsing and process
// plumbing, runnable without opening a window or calling any model.

using System;
using System.Collections.Generic;
using System.Text;

namespace FreefallWidget
{
    public static class SelfTest
    {
        private static int _failed;

        private static void Check(bool ok, string what)
        {
            if (ok) return;
            _failed++;
            Console.WriteLine("FAIL: " + what);
        }

        private static void Equal(string expected, string actual, string what)
        {
            if (expected == actual) return;
            _failed++;
            Console.WriteLine("FAIL: " + what + "\n  expected: " + expected + "\n  actual:   " + actual);
        }

        public static int Run()
        {
            try
            {
                TestText();
                TestDecoder();
                TestArguments();
            }
            catch (Exception ex)
            {
                _failed++;
                Console.WriteLine("FAIL: unexpected " + ex);
            }
            Console.WriteLine(_failed == 0 ? "selftest ok" : "selftest failed: " + _failed);
            return _failed == 0 ? 0 : 1;
        }

        private static void TestText()
        {
            Equal("cmd 1.1  press win+e", CliText.StripStamp("[  2.375] cmd 1.1  press win+e"), "strip stamp");
            Equal("[confirm] x", CliText.StripStamp("[confirm] x"), "no stamp to strip");
            Equal("Press Win+E", CliText.PrettyCommand("press win+e"), "press combo");
            Equal("Press Ctrl+L", CliText.PrettyCommand("press ctrl+l"), "press ctrl");
            Equal("Press Enter", CliText.PrettyCommand("press return"), "press return");
            Equal("Wait 1s", CliText.PrettyCommand("wait 1000"), "wait ms");
            Equal("Wait 0.5s", CliText.PrettyCommand("wait 500"), "wait half second");
            Equal("Click 100, 200", CliText.PrettyCommand("click 100 200"), "click coords");
            Equal("Double-click 100, 200", CliText.PrettyCommand("double 100,200"), "double click");
            Equal("Type [typed 15 chars: text]", CliText.PrettyCommand("type [typed 15 chars: text]"), "type placeholder");
            Equal("Open notepad", CliText.PrettyCommand("open notepad"), "open app");
            Equal("Done \u2014 \"Opened the Downloads folder\"", CliText.PrettyCommand("done \"Opened the Downloads folder\""), "done summary");
            Equal("Done", CliText.PrettyCommand("done"), "bare done");
            Equal("Note: monitor off", CliText.PrettyNote("warning: monitor off"), "warning note");
            Equal("Refusing --live without the input monitor", CliText.PrettyNote("refusing --live without the input monitor"), "refusing note");
            Equal("High risk", CliText.Sentence("high risk"), "sentence");
            Func<IEnumerable<KeyValuePair<string, string>>> apps = () => new[]
            {
                new KeyValuePair<string, string>("Uninstall Thing", "u"),
                new KeyValuePair<string, string>("Google Chrome", "Chrome"),
                new KeyValuePair<string, string>("Notepad", "Notepad!App"),
            };
            Func<string, string> target = t => { Shortcut x = Shortcuts.Match(t, apps); return x == null ? "model" : x.Target; };
            Equal("shell:Downloads", target("open my Downloads folder"), "downloads shortcut");
            Equal("shell:My Pictures", target("open pictures folder"), "pictures shortcut");
            Equal("shell:AppsFolder\\Chrome", target("Open chrome."), "app by alias");
            Equal("shell:AppsFolder\\Notepad!App", target("launch notepad app"), "installed app");
            Equal("https://www.youtube.com", target("open yt"), "site shortcut");
            Equal("model", target("open notepad and type hello"), "longer request goes to the model");
            Equal("model", target("open downloads and delete everything"), "destructive request goes to the model");
            Equal("model", target("open uninstall thing"), "uninstallers go to the model");
            Equal("model", target("open the download folder of chrome"), "unknown name goes to the model");

            ResultInfo r = CliText.ParseResult("[  5.047] result: done after 2 turn(s), 6 command(s): Opened the Downloads folder");
            Check(r != null && r.Status == "done" && r.Turns == 2 && r.Commands == 6 && r.Summary == "Opened the Downloads folder", "parse done result");

            r = CliText.ParseResult("result: unverified after 2 turn(s), 5 command(s); model claimed: Opened File Explorer");
            Check(r != null && r.Status == "unverified" && r.Turns == 2 && r.Commands == 5 && r.Summary == "Opened File Explorer", "parse unverified result");

            r = CliText.ParseResult("result: stopped after 1 turn(s), 0 command(s): Esc twice");
            Check(r != null && r.Status == "stopped" && r.Summary == "Esc twice", "parse stopped result");

            r = CliText.ParseResult("result: max_turns after 6 turn(s), 12 command(s)");
            Check(r != null && r.Status == "max_turns" && r.Summary == "", "parse max_turns result");

            r = CliText.ParseResult("result: error after 1 turn(s), 0 command(s): something failed [boom]");
            Check(r != null && r.Status == "error" && r.Summary == "something failed [boom]", "parse error result");

            Check(CliText.ParseResult("[  1.000] not a result") == null, "non-result ignored");
        }

        private static void TestDecoder()
        {
            List<string> lines = new List<string>();
            List<ConfirmPrompt> confirms = new List<ConfirmPrompt>();
            OutputDecoder d = new OutputDecoder(delegate(string s) { lines.Add(s); }, delegate(ConfirmPrompt p) { confirms.Add(p); });

            d.Feed("[  0.000] freefall 0.3.1 | mode=LIVE | session x\n[  0.078] task: do");
            d.Feed(" a thing\n[  2.375] cmd 1.1  press win+r\n\n[confirm] press win+r  (it ");
            d.Feed("types a shell command). Run it? [y/N] ");
            Check(lines.Count == 4, "three lines and the blank before confirm (got " + lines.Count + ")");
            Check(confirms.Count == 1, "one confirm request");
            Check(lines.Count >= 2 && lines[1] == "[  0.078] task: do a thing", "partial line joined");
            if (confirms.Count == 1)
            {
                Equal("press win+r", confirms[0].Command, "confirm command");
                Equal("it types a shell command", confirms[0].Reason, "confirm reason");
            }

            // After the answer the CLI keeps printing.
            d.Feed("[  4.000] cmd 1.2  done \"ok\"\n[  4.500] result: done after 1 turn(s), 2 command(s): ok\n");
            Check(lines.Count == 6, "two more lines after confirm (got " + lines.Count + ")");
            Check(lines.Count == 6 && lines[5] == "[  4.500] result: done after 1 turn(s), 2 command(s): ok", "result line after confirm");
            Equal("ok", CliText.ParseResult(lines[5]).Summary, "result parsed after confirm");

            // A final partial line is delivered on Flush.
            d.Feed("tail without newline");
            d.Flush();
            Check(lines.Count == 7 && lines[6] == "tail without newline", "flush delivers tail");

            // A confirm prompt at end of stream is delivered on Flush.
            List<ConfirmPrompt> c2 = new List<ConfirmPrompt>();
            OutputDecoder d2 = new OutputDecoder(delegate(string s) { }, delegate(ConfirmPrompt p) { c2.Add(p); });
            d2.Feed("[confirm] click 1 2  (high risk). Run it? [y/N]");
            d2.Flush();
            Check(c2.Count == 1 && c2[0].Command == "click 1 2" && c2[0].Reason == "high risk", "confirm at flush");
        }

        private static void TestArguments()
        {
            Equal("-I -B -m freefall.cli run --quiet \"--text=open the Downloads folder\"",
                CliRunner.BuildArguments("open the Downloads folder", false, true), "dry args");
            Equal("-I -B -m freefall.cli run --quiet \"--text=write a \\\"note\\\"\" --live --yes-live",
                CliRunner.BuildArguments("write a \"note\"", true, true), "live args with quote");
            Equal("-I -B -m freefall.cli run --quiet \"--text=trail\\\\\"",
                CliRunner.BuildArguments("trail\\", false, true), "trailing backslash");
            Equal("\"--text=a\\\\\\\"b\"", CliRunner.QuoteArgument("--text=a\\\"b"), "backslash before quote");
            Equal("plain", "\"plain\"".Trim('"'), "quote sanity");
        }
    }
}
