// =====================================================================
// AV1PipelineSetup.cs   -   installer for the AV1 batch pipeline
//
// Built with the C# compiler that ships inside Windows itself
// (C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe), targeting
// .NET Framework 4.x, which is present on every Windows 10 and 11
// machine. That is deliberate: an installer whose own installation is a
// prerequisite is not an installer. Nothing here needs downloading,
// nothing needs a build toolchain, and the result is a single .exe.
//
// C# 5 ONLY. The in-box compiler is the C# 5 one, so there is no string
// interpolation, no null-conditional operator, no expression-bodied
// member and no "out var". String.Format and explicit types throughout.
//
// The payload - the five Python modules and the config template - is
// embedded as manifest resources by build_installer.ps1.
// =====================================================================
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

namespace AV1PipelineSetup
{
    // -----------------------------------------------------------------
    // One installation step. Keeping them as objects rather than a long
    // procedure is what lets the window show a real step count and name
    // the step that failed.
    // -----------------------------------------------------------------
    internal delegate bool StepAction();

    internal class Step
    {
        public string Name;
        public StepAction Run;
        public bool Fatal;

        public Step(string name, StepAction run, bool fatal)
        {
            Name = name;
            Run = run;
            Fatal = fatal;
        }
    }

    public class MainForm : Form
    {
        // ---- payload ------------------------------------------------
        // Names must match the /resource: switches in build_installer.ps1.
        private static readonly string[] PayloadFiles = new string[] {
            "av1_pipeline_v0_1.py",
            "av1_pipeline_gui_v0_1.py",
            "av1_metadata.py",
            "av1_subs.py",
            "av1_warp.py",
            "av1_upscale_cuda.py"
        };

        // Files written ONLY when they are not there yet. The universe
        // table numbers films inside a story universe and the pipeline
        // adds to it as new films arrive, so a reinstall must not put an
        // older copy back over it.
        private static readonly string[] SeedFiles = new string[] {
            "av1_universe_order.json"
        };

        private const string ConfigResource = "payload.av1_pipeline_config.txt";
        private const string PipelineVersion = "0.309";

        // Python packages the pipeline imports. psutil and argostranslate
        // were BOTH missing from the previous installer's pip line while
        // being imported by the code - psutil for the CPU cap and every
        // resource sample, argostranslate for the whole translation path.
        private static readonly string[] PipPackages = new string[] {
            "numpy", "scipy", "guessit", "psutil", "argostranslate", "pillow"
        };

        // ---- controls -----------------------------------------------
        private TextBox _dest;
        private TextBox _input;
        private TextBox _output;
        private TextBox _tmdb;
        private CheckBox _whisper;
        private CheckBox _shortcut;
        private CheckBox _upscaler;
        private TextBox _log;
        private ProgressBar _bar;
        private Label _status;
        private Button _install;
        private Button _close;
        private Button _browseDest;
        private Button _browseIn;
        private Button _browseOut;

        // ---- state --------------------------------------------------
        private Thread _worker;
        private volatile bool _running;
        private string _python = "";
        private string _installRoot = "";
        private int _warnings;

        public MainForm()
        {
            BuildUi();
        }

        // =============================================================
        // User interface
        // =============================================================
        private void BuildUi()
        {
            Text = "AV1 Pipeline Setup  " + PipelineVersion;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(760, 660);
            MinimumSize = new Size(700, 560);
            Font = new Font("Segoe UI", 9f);

            Label head = new Label();
            head.Text = "AV1 Pipeline " + PipelineVersion;
            head.Font = new Font("Segoe UI", 15f, FontStyle.Bold);
            head.SetBounds(16, 12, 500, 30);
            Controls.Add(head);

            Label sub = new Label();
            sub.Text = "Unattended batch re-encoder. Installs the pipeline, "
                     + "Python, ffmpeg, MKVToolNix and the helper tools.";
            sub.SetBounds(18, 42, 720, 20);
            sub.ForeColor = Color.FromArgb(90, 90, 90);
            Controls.Add(sub);

            int y = 74;
            _dest = AddPathRow("Install to", DefaultInstallDir(), ref y,
                               out _browseDest);
            _input = AddPathRow("Source video folder", DefaultMediaDir("Input"),
                                ref y, out _browseIn);
            _output = AddPathRow("Finished output folder",
                                 DefaultMediaDir("Output"), ref y,
                                 out _browseOut);

            Label lk = new Label();
            lk.Text = "TMDB API key";
            lk.SetBounds(18, y + 4, 130, 20);
            Controls.Add(lk);
            _tmdb = new TextBox();
            _tmdb.SetBounds(152, y, 460, 24);
            Controls.Add(_tmdb);
            Label lk2 = new Label();
            lk2.Text = "optional - naming and artwork lookup works without it, "
                     + "just less well. Free at themoviedb.org.";
            lk2.SetBounds(154, y + 26, 600, 18);
            lk2.ForeColor = Color.FromArgb(110, 110, 110);
            Controls.Add(lk2);
            y += 52;

            _whisper = new CheckBox();
            _whisper.Text = "Download the whisper speech model "
                          + "(1.6 GB, once) - generates subtitles for files "
                          + "that have none";
            _whisper.SetBounds(18, y, 700, 22);
            _whisper.Checked = true;
            Controls.Add(_whisper);
            y += 24;

            _upscaler = new CheckBox();
            _upscaler.Text = "Download Real-ESRGAN - AI upscaler for sources "
                           + "below 1080 lines";
            _upscaler.SetBounds(18, y, 700, 22);
            _upscaler.Checked = true;
            Controls.Add(_upscaler);
            y += 24;

            _shortcut = new CheckBox();
            _shortcut.Text = "Create a desktop shortcut";
            _shortcut.SetBounds(18, y, 400, 22);
            _shortcut.Checked = true;
            Controls.Add(_shortcut);
            y += 32;

            _status = new Label();
            _status.Text = "Ready.";
            _status.SetBounds(18, y, 600, 18);
            _status.Font = new Font("Segoe UI", 9f, FontStyle.Bold);
            Controls.Add(_status);
            y += 22;

            _bar = new ProgressBar();
            _bar.SetBounds(18, y, 724, 16);
            _bar.Anchor = AnchorStyles.Top | AnchorStyles.Left
                        | AnchorStyles.Right;
            Controls.Add(_bar);
            y += 24;

            _log = new TextBox();
            _log.Multiline = true;
            _log.ReadOnly = true;
            _log.ScrollBars = ScrollBars.Vertical;
            _log.BackColor = Color.FromArgb(24, 24, 24);
            _log.ForeColor = Color.FromArgb(215, 215, 215);
            _log.Font = new Font("Consolas", 8.75f);
            _log.SetBounds(18, y, 724, ClientSize.Height - y - 58);
            _log.Anchor = AnchorStyles.Top | AnchorStyles.Left
                        | AnchorStyles.Right | AnchorStyles.Bottom;
            Controls.Add(_log);

            _install = new Button();
            _install.Text = "Install";
            _install.SetBounds(560, ClientSize.Height - 44, 88, 30);
            _install.Anchor = AnchorStyles.Bottom | AnchorStyles.Right;
            _install.Click += new EventHandler(OnInstall);
            Controls.Add(_install);

            _close = new Button();
            _close.Text = "Close";
            _close.SetBounds(654, ClientSize.Height - 44, 88, 30);
            _close.Anchor = AnchorStyles.Bottom | AnchorStyles.Right;
            _close.Click += new EventHandler(OnClose);
            Controls.Add(_close);

            FormClosing += new FormClosingEventHandler(OnFormClosing);
        }

        private TextBox AddPathRow(string label, string value, ref int y,
                                   out Button browse)
        {
            Label l = new Label();
            l.Text = label;
            l.SetBounds(18, y + 4, 130, 20);
            Controls.Add(l);

            TextBox t = new TextBox();
            t.SetBounds(152, y, 500, 24);
            t.Text = value;
            t.Anchor = AnchorStyles.Top | AnchorStyles.Left
                     | AnchorStyles.Right;
            Controls.Add(t);

            Button b = new Button();
            b.Text = "Browse";
            b.SetBounds(660, y - 1, 82, 26);
            b.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            b.Tag = t;
            b.Click += new EventHandler(OnBrowse);
            Controls.Add(b);

            browse = b;
            y += 32;
            return t;
        }

        private void OnBrowse(object sender, EventArgs e)
        {
            Button b = (Button)sender;
            TextBox t = (TextBox)b.Tag;
            FolderBrowserDialog d = new FolderBrowserDialog();
            d.Description = "Choose a folder";
            try
            {
                if (Directory.Exists(t.Text))
                {
                    d.SelectedPath = t.Text;
                }
            }
            catch (Exception) { }
            if (d.ShowDialog(this) == DialogResult.OK)
            {
                t.Text = d.SelectedPath;
            }
        }

        private void OnClose(object sender, EventArgs e)
        {
            Close();
        }

        private void OnFormClosing(object sender, FormClosingEventArgs e)
        {
            if (!_running)
            {
                return;
            }
            DialogResult r = MessageBox.Show(this,
                "The installation is still running. Closing now can leave a "
                + "half-installed folder behind.\r\n\r\nClose anyway?",
                "AV1 Pipeline Setup", MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning);
            if (r != DialogResult.Yes)
            {
                e.Cancel = true;
            }
        }

        // =============================================================
        // Logging - every line the user sees comes through here
        // =============================================================
        private void Log(string text)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<string>(Log), new object[] { text });
                return;
            }
            _log.AppendText(text + "\r\n");
        }

        private void LogHead(string text)
        {
            Log("");
            Log("=== " + text + " " + new string('=',
                Math.Max(4, 62 - text.Length)));
        }

        private void Warn(string text)
        {
            _warnings++;
            Log("  ! " + text);
        }

        private void SetStatus(string text, int done, int total)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<string, int, int>(SetStatus),
                            new object[] { text, done, total });
                return;
            }
            _status.Text = text;
            _bar.Maximum = Math.Max(1, total);
            _bar.Value = Math.Min(_bar.Maximum, Math.Max(0, done));
        }

        private void SetBusy(bool busy)
        {
            if (InvokeRequired)
            {
                BeginInvoke(new Action<bool>(SetBusy), new object[] { busy });
                return;
            }
            _running = busy;
            _install.Enabled = !busy;
            _dest.Enabled = !busy;
            _input.Enabled = !busy;
            _output.Enabled = !busy;
            _tmdb.Enabled = !busy;
            _whisper.Enabled = !busy;
            _upscaler.Enabled = !busy;
            _shortcut.Enabled = !busy;
            _browseDest.Enabled = !busy;
            _browseIn.Enabled = !busy;
            _browseOut.Enabled = !busy;
        }

        // =============================================================
        // Process runner - streams both pipes into the readout live
        // =============================================================
        private int RunCapture(string exe, string args, string workdir,
                               int timeoutSec)
        {
            Log("  > " + exe + " " + args);
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = exe;
            psi.Arguments = args;
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.CreateNoWindow = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            if (!string.IsNullOrEmpty(workdir) && Directory.Exists(workdir))
            {
                psi.WorkingDirectory = workdir;
            }
            try
            {
                Process p = new Process();
                p.StartInfo = psi;
                p.OutputDataReceived += new DataReceivedEventHandler(OnOut);
                p.ErrorDataReceived += new DataReceivedEventHandler(OnOut);
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                if (!p.WaitForExit(timeoutSec * 1000))
                {
                    Warn("timed out after " + timeoutSec + " s; killing it");
                    try { p.Kill(); }
                    catch (Exception) { }
                    return 124;
                }
                // WaitForExit(int) returns before the async readers are
                // guaranteed to have drained. The parameterless overload
                // is what actually flushes them.
                p.WaitForExit();
                return p.ExitCode;
            }
            catch (Exception ex)
            {
                Warn("could not run " + exe + ": " + ex.Message);
                return 127;
            }
        }

        private void OnOut(object sender, DataReceivedEventArgs e)
        {
            if (e.Data == null)
            {
                return;
            }
            string s = e.Data.TrimEnd();
            if (s.Length == 0)
            {
                return;
            }
            if (s.Length > 200)
            {
                s = s.Substring(0, 200) + " ...";
            }
            Log("    " + s);
        }

        private string CaptureOne(string exe, string args, int timeoutSec)
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = exe;
            psi.Arguments = args;
            psi.UseShellExecute = false;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.CreateNoWindow = true;
            try
            {
                Process p = Process.Start(psi);
                string outp = p.StandardOutput.ReadToEnd();
                p.StandardError.ReadToEnd();
                if (!p.WaitForExit(timeoutSec * 1000))
                {
                    try { p.Kill(); }
                    catch (Exception) { }
                    return "";
                }
                return outp.Trim();
            }
            catch (Exception)
            {
                return "";
            }
        }

        private static string Which(string exe)
        {
            try
            {
                string path = Environment.GetEnvironmentVariable("PATH");
                if (path == null)
                {
                    return "";
                }
                string[] exts = new string[] { ".exe", ".cmd", ".bat", "" };
                foreach (string dir in path.Split(';'))
                {
                    if (dir.Trim().Length == 0)
                    {
                        continue;
                    }
                    foreach (string ext in exts)
                    {
                        try
                        {
                            string c = Path.Combine(dir.Trim(), exe + ext);
                            if (File.Exists(c))
                            {
                                return c;
                            }
                        }
                        catch (Exception) { }
                    }
                }
            }
            catch (Exception) { }
            return "";
        }

        // The child processes are started with the environment this
        // process inherited, so a winget install that adds a PATH entry
        // is invisible until we go and re-read it from the registry.
        // Without this, "install Python then use Python" needs the user
        // to close the window and start again, which is exactly what the
        // old PowerShell installer told them to do.
        private void RefreshPath()
        {
            try
            {
                string machine = (string)Microsoft.Win32.Registry.GetValue(
                    "HKEY_LOCAL_MACHINE\\SYSTEM\\CurrentControlSet\\Control"
                    + "\\Session Manager\\Environment", "Path", "");
                string user = (string)Microsoft.Win32.Registry.GetValue(
                    "HKEY_CURRENT_USER\\Environment", "Path", "");
                string combined = (machine == null ? "" : machine);
                if (!string.IsNullOrEmpty(user))
                {
                    combined = combined + ";" + user;
                }
                if (combined.Trim().Length > 0)
                {
                    Environment.SetEnvironmentVariable("PATH", combined);
                }
            }
            catch (Exception ex)
            {
                Log("    (could not refresh PATH: " + ex.Message + ")");
            }
        }

        // =============================================================
        // Defaults
        // =============================================================
        private static string DefaultInstallDir()
        {
            string b = Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(b, "AV1Pipeline");
        }

        private static string DefaultMediaDir(string leaf)
        {
            string b = Environment.GetFolderPath(
                Environment.SpecialFolder.MyVideos);
            if (string.IsNullOrEmpty(b))
            {
                b = Environment.GetFolderPath(
                    Environment.SpecialFolder.MyDocuments);
            }
            return Path.Combine(Path.Combine(b, "AV1Pipeline"), leaf);
        }

        // =============================================================
        // The run
        // =============================================================
        private void OnInstall(object sender, EventArgs e)
        {
            _installRoot = _dest.Text.Trim();
            if (_installRoot.Length == 0)
            {
                MessageBox.Show(this, "Choose a folder to install into.",
                                "AV1 Pipeline Setup");
                return;
            }
            _log.Clear();
            _warnings = 0;
            SetBusy(true);
            _worker = new Thread(new ThreadStart(Work));
            _worker.IsBackground = true;
            _worker.SetApartmentState(ApartmentState.STA);
            _worker.Start();
        }

        private void Work()
        {
            List<Step> steps = new List<Step>();
            steps.Add(new Step("Checking this machine", StepSurvey, true));
            steps.Add(new Step("Stopping anything already running",
                               StepStopRunning, false));
            steps.Add(new Step("Writing the pipeline files", StepFiles, true));
            steps.Add(new Step("Installing Python", StepPython, true));
            steps.Add(new Step("Installing Python packages", StepPip, true));
            steps.Add(new Step("Installing ffmpeg", StepFfmpeg, true));
            steps.Add(new Step("Installing MKVToolNix", StepMkvToolNix, true));
            steps.Add(new Step("Fetching dovi_tool", StepDoviTool, false));
            steps.Add(new Step("Fetching Real-ESRGAN", StepRealesrgan, false));
            steps.Add(new Step("Fetching the whisper model", StepWhisper,
                               false));
            steps.Add(new Step("Writing the configuration", StepConfig, true));
            steps.Add(new Step("Creating shortcuts", StepShortcuts, false));
            steps.Add(new Step("Verifying the installation", StepVerify, true));

            Log("AV1 Pipeline Setup " + PipelineVersion);
            Log("Started " + DateTime.Now.ToString(
                "yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture));
            Log("Installing into: " + _installRoot);

            bool ok = true;
            for (int i = 0; i < steps.Count; i++)
            {
                Step s = steps[i];
                SetStatus(string.Format("Step {0} of {1}: {2}",
                                        i + 1, steps.Count, s.Name),
                          i, steps.Count);
                LogHead(s.Name);
                bool good;
                try
                {
                    good = s.Run();
                }
                catch (Exception ex)
                {
                    Log("  ! " + ex.GetType().Name + ": " + ex.Message);
                    good = false;
                }
                if (!good && s.Fatal)
                {
                    Log("");
                    Log("INSTALLATION STOPPED at: " + s.Name);
                    Log("Nothing above this line was undone. Fix the problem "
                        + "and run the installer again - it is safe to "
                        + "repeat, and your settings are backed up.");
                    SetStatus("Stopped: " + s.Name, steps.Count, steps.Count);
                    ok = false;
                    break;
                }
                if (!good)
                {
                    Warn("this step did not complete, but it is optional; "
                         + "carrying on");
                }
            }

            if (ok)
            {
                SetStatus("Finished.", steps.Count, steps.Count);
                LogHead("Done");
                Log("The AV1 Pipeline is installed in " + _installRoot);
                Log("");
                Log("  Source folder : " + _input.Text.Trim());
                Log("  Output folder : " + _output.Text.Trim());
                Log("  Config file   : " + Path.Combine(_installRoot,
                    "av1_pipeline_config.txt"));
                Log("");
                Log("Start it from the desktop shortcut, or from "
                    + Path.Combine(_installRoot, "AV1 Pipeline.cmd"));
                if (_warnings > 0)
                {
                    Log("");
                    Log(string.Format("{0} warning(s) above. The pipeline "
                        + "will run; some optional tool may be missing.",
                        _warnings));
                }
            }
            SetBusy(false);
        }

        // -------------------------------------------------------------
        // Step 1: what is this machine
        // -------------------------------------------------------------
        private bool StepSurvey()
        {
            Log("  Windows       : " + Environment.OSVersion.VersionString
                + (Environment.Is64BitOperatingSystem ? "  (64-bit)"
                                                      : "  (32-bit)"));
            Log("  Processors    : " + Environment.ProcessorCount
                + " logical");
            if (!Environment.Is64BitOperatingSystem)
            {
                Log("  ! This needs 64-bit Windows.");
                return false;
            }

            // Free space where the install and the working files go.
            try
            {
                string root = Path.GetPathRoot(Path.GetFullPath(_installRoot));
                DriveInfo di = new DriveInfo(root);
                Log(string.Format("  Install drive : {0} {1:N1} GB free",
                    root, di.AvailableFreeSpace / 1073741824.0));
            }
            catch (Exception) { }

            // Every fixed disk, because the pipeline picks its own
            // scratch volume at run time and the user should be able to
            // see what it will have to choose from.
            Log("  Fixed disks   :");
            bool anyRoom = false;
            try
            {
                foreach (DriveInfo di in DriveInfo.GetDrives())
                {
                    if (di.DriveType != DriveType.Fixed || !di.IsReady)
                    {
                        continue;
                    }
                    double freeGb = di.AvailableFreeSpace / 1073741824.0;
                    Log(string.Format("      {0}  {1,8:N1} GB free of "
                        + "{2,8:N1} GB", di.Name, freeGb,
                        di.TotalSize / 1073741824.0));
                    if (freeGb >= 50.0)
                    {
                        anyRoom = true;
                    }
                }
            }
            catch (Exception) { }
            if (!anyRoom)
            {
                Warn("no fixed disk has 50 GB free. The pipeline needs room "
                     + "for working files - roughly three times the size of "
                     + "the largest video it processes.");
            }

            // The graphics card decides whether encoding happens on the
            // GPU or the CPU, and that is the single biggest speed
            // difference the user will experience. Say so up front rather
            // than letting them discover it on the first overnight run.
            string smi = Which("nvidia-smi");
            if (smi.Length == 0)
            {
                string c = "C:\\Program Files\\NVIDIA Corporation\\NVSMI"
                         + "\\nvidia-smi.exe";
                if (File.Exists(c))
                {
                    smi = c;
                }
            }
            if (smi.Length == 0)
            {
                Log("  Graphics      : no NVIDIA card detected");
                Log("                  Encoding will run on the CPU. That is "
                    + "slower but the quality is at least as good.");
                return true;
            }
            string name = CaptureOne(smi, "--query-gpu=name "
                                     + "--format=csv,noheader", 30);
            if (name.Length == 0)
            {
                Log("  Graphics      : NVIDIA driver present, card not "
                    + "readable");
                return true;
            }
            string first = name.Split('\n')[0].Trim();
            Log("  Graphics      : " + first);
            Log("  " + DescribeGpu(first));
            return true;
        }

        // AV1 ENCODE arrived with Ada. This mirrors gpu_generation() in
        // the pipeline and, like it, decides nothing - the pipeline runs
        // a real trial encode at startup and believes that. It is here so
        // the person installing knows what to expect.
        private static string DescribeGpu(string name)
        {
            string low = name.ToLowerInvariant();
            if (Regex.IsMatch(low, "\\brtx\\s*a\\d{3,4}\\b"))
            {
                return "                  Ampere professional card: decodes "
                     + "AV1, cannot encode it. The CPU encoder will be used.";
            }
            Match m = Regex.Match(low, "\\b(?:rtx|gtx)\\s*(\\d{4})\\b");
            if (m.Success)
            {
                int n = int.Parse(m.Groups[1].Value,
                                  CultureInfo.InvariantCulture);
                if (n >= 5000 && n <= 5999)
                {
                    return "                  RTX 50 series (Blackwell): has "
                         + "an AV1 encoder. Full speed.";
                }
                if (n >= 4000 && n <= 4999)
                {
                    return "                  RTX 40 series (Ada): has an AV1 "
                         + "encoder. Full speed.";
                }
                if (n >= 3000 && n <= 3999)
                {
                    return "                  RTX 30 series (Ampere): decodes "
                         + "AV1 but has no AV1 ENCODER - that is a silicon "
                         + "limit, not a driver one.\r\n"
                         + "                  Nothing is wrong and nothing "
                         + "needs fixing: the pipeline uses the CPU encoder "
                         + "instead and every file still completes.\r\n"
                         + "                  Expect hours per film rather "
                         + "than minutes. The picture quality is at least as "
                         + "good.";
                }
                return "                  This generation has no AV1 encoder. "
                     + "The CPU encoder will be used.";
            }
            return "                  Card not recognised. The pipeline runs "
                 + "a test encode at startup and uses whatever works.";
        }

        // -------------------------------------------------------------
        // Step 2: stop anything holding the files open
        // -------------------------------------------------------------
        private bool StepStopRunning()
        {
            string[] names = new string[] { "python", "pythonw" };
            int killed = 0;
            foreach (string n in names)
            {
                try
                {
                    Process[] ps = Process.GetProcessesByName(n);
                    foreach (Process p in ps)
                    {
                        string cl = "";
                        try
                        {
                            cl = p.MainModule.FileName;
                        }
                        catch (Exception) { }
                        // only ours: a python running from the install
                        // folder. Killing every python on the machine
                        // would be an unpleasant surprise.
                        //
                        // A process whose path cannot be read (another
                        // user's, an elevated one) is NOT ours as far as
                        // anyone can tell, so it is left alone. It used
                        // to fall through to Kill() because its empty
                        // path skipped the test. (Audit 2026-10-21. Note
                        // also that python.exe normally lives in Program
                        // Files, not the install folder, so this step
                        // rarely finds the pipeline at all; it is marked
                        // non-critical for that reason.)
                        if (cl.Length == 0 || _installRoot.Length == 0
                            || cl.IndexOf(_installRoot,
                                StringComparison.OrdinalIgnoreCase) < 0)
                        {
                            continue;
                        }
                        try
                        {
                            p.Kill();
                            killed++;
                        }
                        catch (Exception) { }
                    }
                }
                catch (Exception) { }
            }
            Log(killed == 0 ? "  nothing of ours was running"
                            : "  stopped " + killed + " process(es)");
            return true;
        }

        // -------------------------------------------------------------
        // Step 3: unpack the payload
        // -------------------------------------------------------------
        private bool StepFiles()
        {
            Directory.CreateDirectory(_installRoot);

            // Back the config up BEFORE anything is written, so an
            // upgrade never costs the operator their settings.
            string cfg = Path.Combine(_installRoot,
                                      "av1_pipeline_config.txt");
            if (File.Exists(cfg))
            {
                string bak = Path.Combine(_installRoot,
                    "av1_pipeline_config.backup-"
                    + DateTime.Now.ToString("yyyyMMdd-HHmmss",
                        CultureInfo.InvariantCulture) + ".txt");
                File.Copy(cfg, bak, true);
                Log("  existing settings backed up to "
                    + Path.GetFileName(bak));
            }

            foreach (string f in PayloadFiles)
            {
                byte[] data = ReadResource("payload." + f);
                if (data == null)
                {
                    Log("  ! payload missing from this installer: " + f);
                    return false;
                }
                string dest = Path.Combine(_installRoot, f);
                File.WriteAllBytes(dest, data);
                Log(string.Format("  wrote {0,-28} {1,8:N0} bytes",
                                  f, data.Length));
            }

            foreach (string f in SeedFiles)
            {
                string dest = Path.Combine(_installRoot, f);
                if (File.Exists(dest))
                {
                    Log(string.Format("  kept  {0,-28} (already there)", f));
                    continue;
                }
                byte[] data = ReadResource("payload." + f);
                if (data == null)
                {
                    // optional: the pipeline names films without a
                    // universe number when the table is absent
                    Log("  - not in this installer: " + f);
                    continue;
                }
                File.WriteAllBytes(dest, data);
                Log(string.Format("  wrote {0,-28} {1,8:N0} bytes",
                                  f, data.Length));
            }

            // Launcher
            string py = Path.Combine(_installRoot,
                                     "av1_pipeline_gui_v0_1.py");
            StringBuilder cmd = new StringBuilder();
            cmd.AppendLine("@echo off");
            cmd.AppendLine("rem AV1 Pipeline launcher");
            cmd.AppendLine("start \"\" pythonw \"" + py + "\"");
            File.WriteAllText(Path.Combine(_installRoot, "AV1 Pipeline.cmd"),
                              cmd.ToString(), Encoding.ASCII);
            Log("  wrote AV1 Pipeline.cmd");

            File.WriteAllText(
                Path.Combine(_installRoot, "installed_version.txt"),
                "AV1 Pipeline V" + PipelineVersion + " installed "
                + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss",
                    CultureInfo.InvariantCulture) + "\r\n"
                + "Build numbers move by 0.001 on every change.\r\n",
                Encoding.ASCII);
            return true;
        }

        private static byte[] ReadResource(string name)
        {
            Assembly a = Assembly.GetExecutingAssembly();
            Stream s = a.GetManifestResourceStream(name);
            if (s == null)
            {
                return null;
            }
            using (s)
            {
                MemoryStream ms = new MemoryStream();
                byte[] buf = new byte[65536];
                int n;
                while ((n = s.Read(buf, 0, buf.Length)) > 0)
                {
                    ms.Write(buf, 0, n);
                }
                return ms.ToArray();
            }
        }

        // -------------------------------------------------------------
        // Step 4: Python
        // -------------------------------------------------------------
        private bool StepPython()
        {
            _python = FindPython();
            if (_python.Length > 0)
            {
                string v = CaptureOne(_python, "--version", 30);
                Log("  already installed: " + v + "  (" + _python + ")");
                return true;
            }
            string winget = Which("winget");
            if (winget.Length == 0)
            {
                Log("  ! winget is not available on this machine, so Python "
                    + "cannot be installed automatically.");
                Log("  ! Install Python 3.14 from python.org, tick 'Add "
                    + "python.exe to PATH', then run this installer again.");
                return false;
            }
            Log("  installing Python 3.14 - this can take a few minutes");
            RunCapture(winget, "install --id Python.Python.3.14 -e "
                       + "--accept-source-agreements "
                       + "--accept-package-agreements --disable-interactivity",
                       null, 1800);
            RefreshPath();
            _python = FindPython();
            if (_python.Length == 0)
            {
                Log("  ! Python still does not resolve. It may need a new "
                    + "sign-in to appear on PATH.");
                Log("  ! Close this window, open it again, and re-run the "
                    + "installer - everything done so far will be kept.");
                return false;
            }
            Log("  installed: " + CaptureOne(_python, "--version", 30));
            return true;
        }

        private string FindPython()
        {
            string p = Which("python");
            if (p.Length > 0)
            {
                // The Microsoft Store ships a stub called python.exe that
                // does nothing but open the Store. It reports no version,
                // which is how it is told apart.
                string v = CaptureOne(p, "--version", 20);
                if (v.IndexOf("Python 3.",
                              StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return p;
                }
            }
            // The py launcher is more reliable than PATH when several
            // versions are installed.
            string launcher = Which("py");
            if (launcher.Length > 0)
            {
                string v = CaptureOne(launcher, "-3 --version", 20);
                if (v.IndexOf("Python 3.",
                              StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    string real = CaptureOne(launcher,
                        "-3 -c \"import sys;print(sys.executable)\"", 20);
                    if (real.Length > 0 && File.Exists(real))
                    {
                        return real;
                    }
                }
            }
            // Standard per-user install locations, for the case where
            // PATH has not caught up yet.
            string bases = Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData);
            string progs = Path.Combine(bases, "Programs\\Python");
            try
            {
                if (Directory.Exists(progs))
                {
                    string[] dirs = Directory.GetDirectories(progs);
                    Array.Sort(dirs);
                    Array.Reverse(dirs);
                    foreach (string d in dirs)
                    {
                        string c = Path.Combine(d, "python.exe");
                        if (File.Exists(c))
                        {
                            return c;
                        }
                    }
                }
            }
            catch (Exception) { }
            for (int v = 14; v >= 10; v--)
            {
                string c = "C:\\Program Files\\Python3" + v + "\\python.exe";
                if (File.Exists(c))
                {
                    return c;
                }
            }
            return "";
        }

        // -------------------------------------------------------------
        // Step 5: Python packages
        // -------------------------------------------------------------
        private bool StepPip()
        {
            if (_python.Length == 0)
            {
                return false;
            }
            RunCapture(_python, "-m pip install --upgrade pip", null, 900);
            // One at a time so a single failure names itself. argos in
            // particular pulls a large dependency tree and is the one
            // most likely to be unavailable for a brand new Python.
            bool allOk = true;
            foreach (string pkg in PipPackages)
            {
                Log("  installing " + pkg);
                int rc = RunCapture(_python,
                    "-m pip install --disable-pip-version-check " + pkg,
                    null, 1800);
                if (rc != 0)
                {
                    if (pkg == "argostranslate")
                    {
                        Warn("argostranslate would not install. Everything "
                             + "works except translating generated subtitles "
                             + "into another language.");
                    }
                    else if (pkg == "psutil")
                    {
                        Warn("psutil would not install. The pipeline runs, "
                             + "but the CPU cap and the resource logging are "
                             + "reduced.");
                    }
                    else
                    {
                        Log("  ! " + pkg + " failed to install and is "
                            + "required.");
                        allOk = false;
                    }
                }
            }
            if (!allOk)
            {
                return false;
            }
            string check = CaptureOne(_python,
                "-c \"import numpy,scipy,guessit;print('imports ok')\"", 180);
            Log("  " + (check.Length > 0 ? check
                                         : "import check produced nothing"));
            return check.IndexOf("imports ok") >= 0;
        }

        // -------------------------------------------------------------
        // Step 6/7: ffmpeg and MKVToolNix
        // -------------------------------------------------------------
        private bool StepFfmpeg()
        {
            string ff = Which("ffmpeg");
            if (ff.Length == 0)
            {
                string winget = Which("winget");
                if (winget.Length == 0)
                {
                    Log("  ! winget not available; install ffmpeg by hand "
                        + "and put it on PATH.");
                    return false;
                }
                Log("  installing ffmpeg (Gyan full build)");
                RunCapture(winget, "install --id Gyan.FFmpeg -e "
                           + "--accept-source-agreements "
                           + "--accept-package-agreements "
                           + "--disable-interactivity", null, 2400);
                RefreshPath();
                ff = Which("ffmpeg");
            }
            if (ff.Length == 0)
            {
                Log("  ! ffmpeg still does not resolve on PATH.");
                return false;
            }
            string ver = CaptureOne(ff, "-hide_banner -version", 60);
            string firstLine = ver.Split('\n')[0].Trim();
            Log("  " + firstLine);
            Log("  (the pipeline was validated against 8.1.2; it probes "
                + "ffmpeg for what it supports at startup rather than "
                + "assuming, so a newer build is expected to work - the "
                + "verify step below is what confirms it)");

            // The two encoders that matter. Which one gets used is
            // decided by a real trial encode when the pipeline starts.
            string enc = CaptureOne(ff, "-hide_banner -encoders", 60);
            bool nv = enc.IndexOf("av1_nvenc") >= 0;
            bool sv = enc.IndexOf("libsvtav1") >= 0;
            Log("  av1_nvenc (GPU encoder) : " + (nv ? "present" : "MISSING"));
            Log("  libsvtav1 (CPU encoder) : " + (sv ? "present" : "MISSING"));
            if (!nv && !sv)
            {
                Log("  ! This ffmpeg cannot produce AV1 at all. Install the "
                    + "full Gyan build rather than the essentials one.");
                return false;
            }
            if (!nv)
            {
                Warn("no GPU encoder in this build; everything will encode "
                     + "on the CPU.");
            }
            return true;
        }

        private bool StepMkvToolNix()
        {
            string mk = FindMkvmerge();
            if (mk.Length == 0)
            {
                string winget = Which("winget");
                if (winget.Length == 0)
                {
                    Log("  ! winget not available; install MKVToolNix by "
                        + "hand.");
                    return false;
                }
                Log("  installing MKVToolNix");
                RunCapture(winget, "install --id MoritzBunkus.MKVToolNix -e "
                           + "--accept-source-agreements "
                           + "--accept-package-agreements "
                           + "--disable-interactivity", null, 1800);
                RefreshPath();
                mk = FindMkvmerge();
            }
            if (mk.Length == 0)
            {
                Log("  ! mkvmerge not found. The pipeline needs it to "
                    + "assemble finished files.");
                return false;
            }
            Log("  " + CaptureOne(mk, "--version", 60));
            return true;
        }

        private string FindMkvmerge()
        {
            string mk = Which("mkvmerge");
            if (mk.Length > 0)
            {
                return mk;
            }
            string[] c = new string[] {
                "C:\\Program Files\\MKVToolNix\\mkvmerge.exe",
                "C:\\Program Files (x86)\\MKVToolNix\\mkvmerge.exe"
            };
            foreach (string p in c)
            {
                if (File.Exists(p))
                {
                    return p;
                }
            }
            return "";
        }

        // -------------------------------------------------------------
        // Step 8/9/10: downloads
        // -------------------------------------------------------------
        private bool StepDoviTool()
        {
            string dir = "C:\\ProgramData\\dovi_tool";
            string exe = Path.Combine(dir, "dovi_tool.exe");
            if (File.Exists(exe))
            {
                Log("  already present: " + CaptureOne(exe, "--version", 30));
                return true;
            }
            Log("  dovi_tool removes Dolby Vision metadata so those files "
                + "can be encoded. Without it they are skipped.");
            string url = LatestGithubAsset("quietvoid/dovi_tool",
                                           "x86_64-pc-windows-msvc.zip");
            if (url.Length == 0)
            {
                Warn("could not find a dovi_tool download.");
                return false;
            }
            string zip = Path.Combine(Path.GetTempPath(), "dovi_tool.zip");
            if (!Download(url, zip, "dovi_tool"))
            {
                return false;
            }
            Directory.CreateDirectory(dir);
            if (!Unzip(zip, dir))
            {
                return false;
            }
            TryDelete(zip);
            exe = FindFileBelow(dir, "dovi_tool.exe");
            if (exe.Length == 0)
            {
                Warn("the archive did not contain dovi_tool.exe");
                return false;
            }
            if (!string.Equals(exe, Path.Combine(dir, "dovi_tool.exe"),
                               StringComparison.OrdinalIgnoreCase))
            {
                File.Copy(exe, Path.Combine(dir, "dovi_tool.exe"), true);
            }
            Log("  installed: " + CaptureOne(Path.Combine(dir,
                "dovi_tool.exe"), "--version", 30));
            return true;
        }

        private bool StepRealesrgan()
        {
            if (!_upscaler.Checked)
            {
                Log("  skipped by choice. Files below 1080 lines will be "
                    + "scaled up with lanczos instead of the AI model.");
                return true;
            }
            string dir = "C:\\ProgramData\\realesrgan";
            string exe = Path.Combine(dir, "realesrgan-ncnn-vulkan.exe");
            if (File.Exists(exe))
            {
                Log("  already present");
                return true;
            }
            // THE MODELS ARE THE POINT, AND THEY ARE NOT IN THE OBVIOUS
            // PLACE.
            //
            // Real-ESRGAN-ncnn-vulkan's own release zips contain the
            // executable, two DLLs and nothing else - no weights at all.
            // Installing from there produces an upscaler that cannot
            // load a model, and every source under 1080 lines then fails
            // rather than falling back. The bundle published by the MAIN
            // Real-ESRGAN repo is the one carrying models/, and it is
            // the 45 MB asset rather than the 2 MB one.
            string url = GithubAssetAnyRelease(
                "xinntao/Real-ESRGAN", "ncnn-vulkan", "windows.zip");
            if (url.Length == 0)
            {
                Warn("could not find a Real-ESRGAN download.");
                return false;
            }
            string zip = Path.Combine(Path.GetTempPath(), "realesrgan.zip");
            if (!Download(url, zip, "Real-ESRGAN"))
            {
                return false;
            }
            Directory.CreateDirectory(dir);
            if (!Unzip(zip, dir))
            {
                return false;
            }
            TryDelete(zip);
            string found = FindFileBelow(dir, "realesrgan-ncnn-vulkan.exe");
            if (found.Length == 0)
            {
                Warn("the archive did not contain the upscaler.");
                return false;
            }
            if (!string.Equals(found, exe, StringComparison.OrdinalIgnoreCase))
            {
                // The models folder has to sit beside the exe, so move the
                // whole containing directory's contents up rather than
                // just the one file.
                string srcDir = Path.GetDirectoryName(found);
                foreach (string f in Directory.GetFiles(srcDir))
                {
                    File.Copy(f, Path.Combine(dir, Path.GetFileName(f)), true);
                }
                string models = Path.Combine(srcDir, "models");
                if (Directory.Exists(models))
                {
                    CopyTree(models, Path.Combine(dir, "models"));
                }
            }
            // Verify the artifact rather than trusting the download. An
            // exe with no models is worse than no exe at all: the
            // pipeline would see the tool, choose the upscale path, and
            // fail every file it applies to.
            if (!File.Exists(exe))
            {
                Warn("the archive did not yield the upscaler executable.");
                return false;
            }
            string mdir = Path.Combine(dir, "models");
            int modelCount = 0;
            if (Directory.Exists(mdir))
            {
                modelCount = Directory.GetFiles(mdir, "*.param").Length;
            }
            Log("  installed to " + dir);
            Log("  model files present: " + modelCount);
            if (modelCount == 0)
            {
                Warn("the upscaler installed WITHOUT any models. Sources "
                     + "below 1080 lines will be scaled up with lanczos "
                     + "instead of the AI model - which works, and is what "
                     + "the pipeline falls back to on its own.");
                return false;
            }
            return true;
        }

        private bool StepWhisper()
        {
            if (!_whisper.Checked)
            {
                Log("  skipped by choice. Files with no subtitle track will "
                    + "simply not get generated subtitles.");
                return true;
            }
            string dir = "C:\\ProgramData\\whisper";
            string model = Path.Combine(dir, "ggml-large-v3-turbo.bin");
            if (File.Exists(model))
            {
                FileInfo fi = new FileInfo(model);
                if (fi.Length > 1000000000L)
                {
                    Log(string.Format("  already present ({0:N2} GB)",
                                      fi.Length / 1073741824.0));
                    return true;
                }
                Log("  the existing model looks truncated; fetching it again");
                TryDelete(model);
            }
            Directory.CreateDirectory(dir);
            string url = "https://huggingface.co/ggerganov/whisper.cpp/"
                       + "resolve/main/ggml-large-v3-turbo.bin";
            Log("  about 1.6 GB, downloaded once. This is the slow step.");
            if (!Download(url, model, "whisper model"))
            {
                return false;
            }
            FileInfo got = new FileInfo(model);
            if (got.Length < 1000000000L)
            {
                Warn("the download looks truncated; removing it.");
                TryDelete(model);
                return false;
            }
            Log(string.Format("  installed ({0:N2} GB)",
                              got.Length / 1073741824.0));
            return true;
        }

        // -------------------------------------------------------------
        // Downloads
        // -------------------------------------------------------------
        // Walk every release, newest first, for an asset whose name
        // contains `contains` AND ends with `endsWith`.
        //
        // "latest" is not good enough here. The Real-ESRGAN bundle
        // carrying the ncnn models was last published under v0.2.5.0
        // and the repo has tagged releases since, so asking for the
        // latest release finds no ncnn asset at all. Two filters rather
        // than one because that repo also publishes .pth weights for
        // the PyTorch version, which this tool cannot read.
        private string GithubAssetAnyRelease(string repo, string contains,
                                             string endsWith)
        {
            try
            {
                string json = HttpGet("https://api.github.com/repos/" + repo
                                      + "/releases?per_page=100");
                if (json.Length == 0)
                {
                    return "";
                }
                MatchCollection ms = Regex.Matches(json,
                    "\"browser_download_url\"\\s*:\\s*\"([^\"]+)\"");
                foreach (Match m in ms)
                {
                    string u = m.Groups[1].Value;
                    if (u.IndexOf(contains,
                            StringComparison.OrdinalIgnoreCase) >= 0
                        && u.EndsWith(endsWith,
                            StringComparison.OrdinalIgnoreCase))
                    {
                        return u;
                    }
                }
            }
            catch (Exception ex)
            {
                Warn("GitHub lookup failed: " + ex.Message);
            }
            return "";
        }

        private string LatestGithubAsset(string repo, string endsWith)
        {
            try
            {
                string api = "https://api.github.com/repos/" + repo
                           + "/releases/latest";
                string json = HttpGet(api);
                if (json.Length == 0)
                {
                    return "";
                }
                // A regex rather than a JSON parser: .NET Framework has
                // no JSON support in the box, and pulling one in would
                // make this installer need an installer.
                MatchCollection ms = Regex.Matches(json,
                    "\"browser_download_url\"\\s*:\\s*\"([^\"]+)\"");
                foreach (Match m in ms)
                {
                    string u = m.Groups[1].Value;
                    if (u.EndsWith(endsWith,
                                   StringComparison.OrdinalIgnoreCase))
                    {
                        return u;
                    }
                }
                // Nothing matched exactly; take any Windows zip.
                foreach (Match m in ms)
                {
                    string u = m.Groups[1].Value;
                    if (u.IndexOf("windows",
                            StringComparison.OrdinalIgnoreCase) >= 0
                        && u.EndsWith(".zip",
                            StringComparison.OrdinalIgnoreCase))
                    {
                        return u;
                    }
                }
            }
            catch (Exception ex)
            {
                Warn("GitHub lookup failed: " + ex.Message);
            }
            return "";
        }

        private string HttpGet(string url)
        {
            try
            {
                HttpWebRequest r = (HttpWebRequest)WebRequest.Create(url);
                r.UserAgent = "AV1PipelineSetup/" + PipelineVersion;
                r.Timeout = 60000;
                using (WebResponse resp = r.GetResponse())
                using (StreamReader sr = new StreamReader(
                    resp.GetResponseStream()))
                {
                    return sr.ReadToEnd();
                }
            }
            catch (Exception ex)
            {
                Warn("could not reach " + url + ": " + ex.Message);
                return "";
            }
        }

        private bool Download(string url, string dest, string label)
        {
            Log("  downloading " + label);
            Log("    from " + url);
            try
            {
                HttpWebRequest r = (HttpWebRequest)WebRequest.Create(url);
                r.UserAgent = "AV1PipelineSetup/" + PipelineVersion;
                r.Timeout = 120000;
                r.ReadWriteTimeout = 300000;
                using (WebResponse resp = r.GetResponse())
                using (Stream src = resp.GetResponseStream())
                using (FileStream fs = new FileStream(dest, FileMode.Create,
                    FileAccess.Write, FileShare.None, 1 << 20))
                {
                    long total = resp.ContentLength;
                    byte[] buf = new byte[1 << 20];
                    long done = 0;
                    int lastPct = -1;
                    DateTime started = DateTime.UtcNow;
                    int n;
                    while ((n = src.Read(buf, 0, buf.Length)) > 0)
                    {
                        fs.Write(buf, 0, n);
                        done += n;
                        if (total > 0)
                        {
                            int pct = (int)(100L * done / total);
                            // every 5 pct, or the readout becomes a
                            // thousand lines of noise
                            if (pct >= lastPct + 5)
                            {
                                lastPct = pct;
                                double secs = (DateTime.UtcNow - started)
                                    .TotalSeconds;
                                double mbs = secs > 0.1
                                    ? (done / 1048576.0) / secs : 0.0;
                                Log(string.Format(
                                    "    {0,3}%  {1,7:N1} MB of {2,7:N1} MB"
                                    + "  {3,6:N1} MB/s", pct,
                                    done / 1048576.0, total / 1048576.0, mbs));
                            }
                        }
                    }
                }
                return true;
            }
            catch (Exception ex)
            {
                Warn("download failed: " + ex.Message);
                TryDelete(dest);
                return false;
            }
        }

        private bool Unzip(string zip, string dir)
        {
            try
            {
                Log("  extracting");
                using (ZipArchive a = ZipFile.OpenRead(zip))
                {
                    foreach (ZipArchiveEntry e in a.Entries)
                    {
                        if (e.Length == 0 && e.Name.Length == 0)
                        {
                            continue;
                        }
                        string target = Path.GetFullPath(
                            Path.Combine(dir, e.FullName));
                        // Refuse an entry that would land outside the
                        // target folder. A malformed or hostile archive
                        // should not be able to write anywhere it likes.
                        if (!target.StartsWith(Path.GetFullPath(dir),
                                StringComparison.OrdinalIgnoreCase))
                        {
                            Warn("archive entry skipped: " + e.FullName);
                            continue;
                        }
                        Directory.CreateDirectory(
                            Path.GetDirectoryName(target));
                        e.ExtractToFile(target, true);
                    }
                }
                return true;
            }
            catch (Exception ex)
            {
                Warn("could not extract: " + ex.Message);
                return false;
            }
        }

        private static void CopyTree(string src, string dst)
        {
            Directory.CreateDirectory(dst);
            foreach (string f in Directory.GetFiles(src))
            {
                File.Copy(f, Path.Combine(dst, Path.GetFileName(f)), true);
            }
            foreach (string d in Directory.GetDirectories(src))
            {
                CopyTree(d, Path.Combine(dst, Path.GetFileName(d)));
            }
        }

        private static string FindFileBelow(string dir, string name)
        {
            try
            {
                string[] hits = Directory.GetFiles(dir, name,
                                                   SearchOption.AllDirectories);
                if (hits.Length > 0)
                {
                    return hits[0];
                }
            }
            catch (Exception) { }
            return "";
        }

        private static void TryDelete(string p)
        {
            try
            {
                if (File.Exists(p))
                {
                    File.Delete(p);
                }
            }
            catch (Exception) { }
        }

        // -------------------------------------------------------------
        // Step 11: configuration
        // -------------------------------------------------------------
        private bool StepConfig()
        {
            byte[] raw = ReadResource(ConfigResource);
            if (raw == null)
            {
                Log("  ! the config template is missing from this installer.");
                return false;
            }
            string text = Encoding.UTF8.GetString(raw);
            List<string> lines = new List<string>(
                text.Replace("\r\n", "\n").Split('\n'));

            string inDir = _input.Text.Trim();
            string outDir = _output.Text.Trim();
            Directory.CreateDirectory(inDir);
            Directory.CreateDirectory(outDir);

            SetKey(lines, "src", inDir);
            SetKey(lines, "dst", outDir);

            // THE ENCODER MUST BE "auto" ON A MACHINE WE DO NOT KNOW.
            //
            // The development machine's config said "nvenc", which forces
            // the GPU encoder and ABORTS THE RUN if it will not start.
            // On any RTX 30 series card - which cannot encode AV1 at all -
            // that setting turns a working CPU fallback into a pipeline
            // that refuses to start, with an error about a config key the
            // person never set.
            SetKey(lines, "encoder", "auto");

            // Blank means "choose the fastest local disk with room, open a
            // session directory on it, and delete that directory when the
            // run ends". That is the correct setting on a machine whose
            // drive letters we cannot know.
            SetKey(lines, "sr_tmp_dir", "");
            SetKey(lines, "scratch_auto", "1");

            // The development machine's personal TMDB key must never ship
            // inside an installer handed to someone else.
            //
            // ...but an UPGRADE must not lose the key this machine already
            // has. The box starts empty, so an in-place reinstall used to
            // write a config with no key at all, and every later batch
            // kept its source names with nothing saying why (found in the
            // 2026-10-21 audit). Left empty, the box now means "keep
            // whatever key is already here".
            string key = _tmdb.Text.Trim();
            string cfgOld = Path.Combine(_installRoot,
                                         "av1_pipeline_config.txt");
            bool keptKey = false;
            if (key.Length == 0 && File.Exists(cfgOld))
            {
                string old = ReadKeyValue(cfgOld, "tmdb_api_key");
                if (old.Length > 0)
                {
                    key = old;
                    keptKey = true;
                }
            }
            SetKey(lines, "tmdb_api_key", key);

            SetKey(lines, "whisper_model_dir", "C:\\ProgramData\\whisper");
            SetKey(lines, "ffmpeg_dir", "");
            SetKey(lines, "log_dir", "");

            string cfg = Path.Combine(_installRoot,
                                      "av1_pipeline_config.txt");
            File.WriteAllText(cfg, string.Join("\r\n", lines.ToArray()),
                              new UTF8Encoding(false));
            Log("  wrote " + cfg);
            Log("  source      : " + inDir);
            Log("  destination : " + outDir);
            Log("  encoder     : auto  (GPU when the card can, CPU when it "
                + "cannot)");
            Log("  scratch     : chosen automatically at run time, and "
                + "removed when the run ends");
            if (keptKey)
            {
                Log("  TMDB key    : kept the one already in the config");
            }
            else if (key.Length == 0)
            {
                // Not "naming still works from the filename": with no key
                // there is no lookup at all, so finished files keep their
                // source names. Say so, so it is not found out later.
                Warn("No TMDB key: finished files will keep their source "
                     + "file names (no lookup, no renaming). Add one later "
                     + "as tmdb_api_key in av1_pipeline_config.txt.");
            }
            return true;
        }

        private static string ReadKeyValue(string path, string key)
        {
            try
            {
                Regex re = new Regex("^\\s*" + Regex.Escape(key)
                                     + "\\s*=\\s*(.*)$");
                foreach (string raw in File.ReadAllLines(path))
                {
                    string line = raw;
                    int hash = line.IndexOf('#');
                    if (hash >= 0)
                    {
                        line = line.Substring(0, hash);
                    }
                    Match m = re.Match(line);
                    if (m.Success)
                    {
                        return m.Groups[1].Value.Trim();
                    }
                }
            }
            catch (Exception)
            {
            }
            return "";
        }

        private static void SetKey(List<string> lines, string key,
                                   string value)
        {
            Regex re = new Regex("^\\s*" + Regex.Escape(key) + "\\s*=");
            for (int i = 0; i < lines.Count; i++)
            {
                if (re.IsMatch(lines[i]))
                {
                    lines[i] = key + " = " + value;
                    return;
                }
            }
            lines.Add(key + " = " + value);
        }

        // -------------------------------------------------------------
        // Step 12: shortcuts
        // -------------------------------------------------------------
        private bool StepShortcuts()
        {
            if (!_shortcut.Checked)
            {
                Log("  skipped by choice");
                return true;
            }
            string desktop = Environment.GetFolderPath(
                Environment.SpecialFolder.DesktopDirectory);
            string link = Path.Combine(desktop, "AV1 Pipeline.lnk");
            string target = Path.Combine(_installRoot, "AV1 Pipeline.cmd");
            // WScript.Shell through COM late binding, which needs no
            // reference assembly and works on a stock machine.
            try
            {
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                if (t == null)
                {
                    Warn("Windows Script Host is not available; no shortcut.");
                    return false;
                }
                object shell = Activator.CreateInstance(t);
                object sc = t.InvokeMember("CreateShortcut",
                    System.Reflection.BindingFlags.InvokeMethod, null, shell,
                    new object[] { link });
                Type st = sc.GetType();
                st.InvokeMember("TargetPath",
                    System.Reflection.BindingFlags.SetProperty, null, sc,
                    new object[] { target });
                st.InvokeMember("WorkingDirectory",
                    System.Reflection.BindingFlags.SetProperty, null, sc,
                    new object[] { _installRoot });
                st.InvokeMember("Description",
                    System.Reflection.BindingFlags.SetProperty, null, sc,
                    new object[] { "AV1 batch re-encoder" });
                st.InvokeMember("Save",
                    System.Reflection.BindingFlags.InvokeMethod, null, sc,
                    new object[] { });
                Log("  desktop shortcut created");
                return true;
            }
            catch (Exception ex)
            {
                Warn("could not create the shortcut: " + ex.Message);
                return false;
            }
        }

        // -------------------------------------------------------------
        // Step 13: prove it works
        // -------------------------------------------------------------
        private bool StepVerify()
        {
            Log("  running the pipeline's own self test - 118 checks, no "
                + "media and no GPU needed");
            string script = Path.Combine(_installRoot,
                                         "av1_pipeline_v0_1.py");
            int rc = RunCapture(_python, "\"" + script + "\" --selftest",
                                _installRoot, 900);
            if (rc != 0)
            {
                Log("  ! the self test did not pass (exit " + rc + ").");
                Log("  ! The lines above name the check that failed.");
                return false;
            }
            Log("  self test passed");
            Log("");
            Log("  The pipeline decides which encoder to use by running a "
                + "real one-second encode when it first starts, so the very "
                + "first run will report what this machine can do.");
            return true;
        }
    }

    public static class Program
    {
        [STAThread]
        public static void Main()
        {
            // GitHub and Hugging Face both refuse anything below TLS 1.2,
            // and .NET Framework 4.x defaults to whatever the OS picks,
            // which on an un-patched machine is still TLS 1.0. Without
            // this every download fails with a bare "connection closed".
            try
            {
                ServicePointManager.SecurityProtocol =
                    (SecurityProtocolType)3072 | (SecurityProtocolType)12288;
            }
            catch (Exception) { }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }
}
