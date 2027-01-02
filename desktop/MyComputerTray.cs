using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("My Computer")]
[assembly: AssemblyDescription("My Computer Cross-Device LAN Companion")]
[assembly: AssemblyCompany("My Computer")]
[assembly: AssemblyProduct("My Computer")]
[assembly: AssemblyVersion("2.2.4.0")]
[assembly: AssemblyFileVersion("2.2.4.0")]

namespace MyComputerApp
{
    internal static class Program
    {
        private const string MutexName = @"Global\MyComputer_Standalone_Tray_v1";
        private const string ServerStartMutexName = @"Global\MyComputer_ServerStart_v1";
        private const string RunRegKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string RunRegName = "MyComputer";
        private const int ServerPort = 19800;
        private const string AppUrl = "http://127.0.0.1:19800";

        private static bool _nonInteractiveMode = false;

        private static void ShowTrayNotice(string message, MessageBoxIcon icon)
        {
            if (_nonInteractiveMode || !Environment.UserInteractive)
            {
                LogTrayEvent("Non-interactive notice (" + icon + "): " + message);
                return;
            }
            MessageBox.Show(message, "My Computer", MessageBoxButtons.OK, icon);
        }

        private static readonly object _logLock = new object();

        private static void LogTrayEvent(string message)
        {
            lock (_logLock)
            {
                try
                {
                    string logDir = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "MyComputer"
                    );
                    Directory.CreateDirectory(logDir);
                    string logFile = Path.Combine(logDir, "tray.log");
                    const long maxLogBytes = 2L * 1024L * 1024L;
                    FileInfo fi = new FileInfo(logFile);
                    if (fi.Exists && fi.Length >= maxLogBytes)
                    {
                        string rotated = Path.Combine(logDir, "tray.log.1");
                        if (File.Exists(rotated))
                        {
                            File.Delete(rotated);
                        }
                        File.Move(logFile, rotated);
                    }
                    File.AppendAllText(
                        logFile,
                        string.Format("[{0:yyyy-MM-dd HH:mm:ss}] {1}{2}", DateTime.Now, message, Environment.NewLine),
                        Encoding.UTF8
                    );
                }
                catch { }
            }
        }

        private static bool TryAcquireOrRecoverMutex(Mutex m, string mutexName, bool initiallyOwned, string pathLabel)
        {
            if (!initiallyOwned)
            {
                return false;
            }
            try
            {
                if (m.WaitOne(0))
                {
                    LogTrayEvent("Acquired existing unowned mutex (" + pathLabel + "): " + mutexName);
                    return true;
                }
            }
            catch (AbandonedMutexException)
            {
                LogTrayEvent("Recovered abandoned mutex (" + pathLabel + "): " + mutexName);
                return true;
            }
            return false;
        }

        private static Mutex OpenOrCreateSharedMutex(string globalName, bool initiallyOwned, out bool createdNew)
        {
            MutexSecurity security = new MutexSecurity();
            security.AddAccessRule(new MutexAccessRule(
                new SecurityIdentifier(WellKnownSidType.AuthenticatedUserSid, null),
                MutexRights.Modify | MutexRights.Synchronize,
                AccessControlType.Allow));
            security.AddAccessRule(new MutexAccessRule(
                new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null),
                MutexRights.FullControl,
                AccessControlType.Allow));
            security.AddAccessRule(new MutexAccessRule(
                new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null),
                MutexRights.FullControl,
                AccessControlType.Allow));

            try
            {
                Mutex m = new Mutex(initiallyOwned, globalName, out createdNew, security);
                try
                {
                    if (!createdNew)
                    {
                        createdNew = TryAcquireOrRecoverMutex(m, globalName, initiallyOwned, "primary path");
                        if (!createdNew)
                        {
                            LogTrayEvent("Reused existing mutex (existing DACL retained): " + globalName);
                        }
                    }
                    return m;
                }
                catch
                {
                    m.Dispose();
                    throw;
                }
            }
            catch (UnauthorizedAccessException ex)
            {
                LogTrayEvent("Global mutex access denied (" + globalName + "): " + ex.Message);
                try
                {
                    Mutex existing = Mutex.OpenExisting(globalName, MutexRights.Modify | MutexRights.Synchronize);
                    try
                    {
                        createdNew = TryAcquireOrRecoverMutex(existing, globalName, initiallyOwned, "OpenExisting path");
                        LogTrayEvent("Opened existing global mutex via OpenExisting: " + globalName);
                        return existing;
                    }
                    catch
                    {
                        existing.Dispose();
                        throw;
                    }
                }
                catch (WaitHandleCannotBeOpenedException openEx)
                {
                    string localName = globalName.StartsWith(@"Global\", StringComparison.OrdinalIgnoreCase)
                        ? @"Local\" + globalName.Substring(7)
                        : globalName;
                    LogTrayEvent("Falling back to Local mutex (" + localName + ") because global mutex does not exist: " + openEx.Message);
                    Mutex localM = new Mutex(initiallyOwned, localName, out createdNew);
                    try
                    {
                        if (!createdNew)
                        {
                            createdNew = TryAcquireOrRecoverMutex(localM, localName, initiallyOwned, "Local fallback path");
                        }
                        return localM;
                    }
                    catch
                    {
                        localM.Dispose();
                        throw;
                    }
                }
            }
            catch (PlatformNotSupportedException)
            {
                return new Mutex(initiallyOwned, globalName, out createdNew);
            }
        }

        [STAThread]
        private static int Main(string[] args)
        {
            try
            {
                bool silentStart = false;
                foreach (string a in args)
                {
                    if (string.Equals(a, "--silent-start", StringComparison.OrdinalIgnoreCase))
                    {
                        silentStart = true;
                    }
                    else if (string.Equals(a, "--headless", StringComparison.OrdinalIgnoreCase) ||
                             string.Equals(a, "--no-ui", StringComparison.OrdinalIgnoreCase))
                    {
                        _nonInteractiveMode = true;
                    }
                }
                bool createdNew;
                using (Mutex mutex = OpenOrCreateSharedMutex(MutexName, true, out createdNew))
                {
                    if (!createdNew)
                    {
                        if (!silentStart)
                        {
                            return EnsureServerReadyAndLaunchCode();
                        }
                        return 0;
                    }

                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    Application.Run(new TrayContext(silentStart));
                    return 0;
                }
            }
            catch (UnauthorizedAccessException ex)
            {
                LogTrayEvent("Mutex access error: " + ex.Message);
                return 4;
            }
            catch (Exception ex)
            {
                LogTrayEvent("Fatal startup error: " + ex.Message);
                return 1;
            }
        }

        internal static string GetRootDir()
        {
            return Path.GetDirectoryName(Application.ExecutablePath) ?? AppDomain.CurrentDomain.BaseDirectory;
        }

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr SendMessage(IntPtr hWnd, int Msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
        private const int WM_SETICON = 0x0080;

        private static Icon _cachedBigIcon;
        private static Icon _cachedSmallIcon;

        internal static string ResolveIconPath()
        {
            string p1 = Path.Combine(GetRootDir(), "desktop", "MyComputer.ico");
            if (File.Exists(p1)) return p1;
            string p2 = Path.Combine(GetRootDir(), "MyComputer.ico");
            if (File.Exists(p2)) return p2;
            return "";
        }

        internal static void ApplyAppWindowIconAsync(int targetPid = 0)
        {
            int matchPid = targetPid > 0 ? targetPid : Process.GetCurrentProcess().Id;
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string icoPath = ResolveIconPath();
                    if (string.IsNullOrEmpty(icoPath)) return;
                    if (_cachedBigIcon == null) _cachedBigIcon = new Icon(icoPath, 48, 48);
                    if (_cachedSmallIcon == null) _cachedSmallIcon = new Icon(icoPath, 16, 16);
                    for (int attempt = 0; attempt < 30; attempt++)
                    {
                        Thread.Sleep(250);
                        bool applied = false;
                        EnumWindows((hWnd, lParam) =>
                        {
                            if (!IsWindowVisible(hWnd)) return true;
                            uint wndPid = 0;
                            GetWindowThreadProcessId(hWnd, out wndPid);
                            if (wndPid == (uint)matchPid)
                            {
                                SendMessage(hWnd, WM_SETICON, new IntPtr(1), _cachedBigIcon.Handle);
                                SendMessage(hWnd, WM_SETICON, new IntPtr(0), _cachedSmallIcon.Handle);
                                applied = true;
                            }
                            return true;
                        }, IntPtr.Zero);
                        if (applied && attempt >= 10) break;
                    }
                }
                catch { }
            });
        }

        internal static string ResolvePythonw(string root)
        {
            try
            {
                string bundled = Path.Combine(root, "runtime", "pythonw.exe");
                if (File.Exists(bundled)) return bundled;
            }
            catch { }

            string[] candidates = new string[] { "pythonw.exe", "pyw.exe", "python.exe" };
            string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
            char[] invalidChars = Path.GetInvalidPathChars();
            foreach (string cand in candidates)
            {
                foreach (string dir in pathEnv.Split(';'))
                {
                    string trimmed = dir.Trim().Trim('"').Trim();
                    if (string.IsNullOrEmpty(trimmed) || trimmed.IndexOfAny(invalidChars) >= 0) continue;
                    try
                    {
                        string full = Path.Combine(trimmed, cand);
                        if (File.Exists(full) && full.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) < 0)
                        {
                            return full;
                        }
                    }
                    catch { }
                }
            }

            // Fallback: check common local Python install directories when PATH is missing/restricted
            try
            {
                string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) ?? "";
                string[] searchRoots = new string[]
                {
                    Path.Combine(localApp, "Programs", "Python"),
                    @"C:\",
                    @"D:\"
                };
                foreach (string baseDir in searchRoots)
                {
                    if (string.IsNullOrEmpty(baseDir) || !Directory.Exists(baseDir)) continue;
                    string[] pyDirs = Directory.GetDirectories(baseDir, "Python3*");
                    Array.Sort(pyDirs);
                    Array.Reverse(pyDirs);
                    foreach (string pyDir in pyDirs)
                    {
                        foreach (string cand in candidates)
                        {
                            try
                            {
                                string full = Path.Combine(pyDir, cand);
                                if (File.Exists(full)) return full;
                            }
                            catch { }
                        }
                    }
                }
            }
            catch { }

            return null;
        }

        internal static bool IsServerHttpReady()
        {
            if (!IsPortListening(ServerPort)) return false;
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(AppUrl + "/");
                req.Method = "GET";
                req.Timeout = 450;
                req.ReadWriteTimeout = 450;
                req.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    int code = (int)resp.StatusCode;
                    return code >= 200 && code < 500;
                }
            }
            catch (WebException wex)
            {
                return wex.Response != null;
            }
            catch
            {
                return false;
            }
        }

        internal static bool WaitForServerPort(int maxWaitMs, Process proc)
        {
            int waited = 0;
            while (waited < maxWaitMs)
            {
                if (IsServerHttpReady())
                {
                    return true;
                }
                if (proc != null)
                {
                    try
                    {
                        if (proc.HasExited)
                        {
                            return IsServerHttpReady() || IsPortListening(ServerPort);
                        }
                    }
                    catch { }
                }
                Thread.Sleep(150);
                waited += 150;
            }
            return IsServerHttpReady() || IsPortListening(ServerPort);
        }

        internal static Process StartServerProcess(out string errMsg)
        {
            errMsg = "";
            string root = GetRootDir();
            string serverPy = Path.Combine(root, "desktop", "server.py");
            if (!File.Exists(serverPy))
            {
                errMsg = "未找到后台服务文件：" + serverPy;
                return null;
            }
            string py = ResolvePythonw(root);
            if (string.IsNullOrEmpty(py))
            {
                errMsg = "未检测到 Python 运行环境。请安装 Python 3.10+ 或使用完整绿色包运行 My Computer。";
                return null;
            }
            try
            {
                return Process.Start(new ProcessStartInfo
                {
                    FileName = py,
                    Arguments = string.Format("\"{0}\"", serverPy),
                    WorkingDirectory = Path.Combine(root, "desktop"),
                    CreateNoWindow = true,
                    UseShellExecute = false
                });
            }
            catch (Exception ex)
            {
                errMsg = "启动 My Computer 后台服务失败：" + ex.Message;
                return null;
            }
        }

        internal static int EnsureServerReadyAndLaunchCode()
        {
            if (!IsServerHttpReady() && !IsPortListening(ServerPort))
            {
                bool acquired = false;
                bool dummyCreated;
                using (Mutex startMutex = OpenOrCreateSharedMutex(ServerStartMutexName, false, out dummyCreated))
                {
                    try
                    {
                        acquired = startMutex.WaitOne(3500);
                    }
                    catch (AbandonedMutexException)
                    {
                        acquired = true;
                        LogTrayEvent("Recovered abandoned ServerStartMutex");
                    }
                    if (!acquired)
                    {
                        if (!WaitForServerPort(2500, null) && !IsServerHttpReady())
                        {
                            ShowTrayNotice("My Computer 后台服务正在启动或等待锁超时，请稍候重试。", MessageBoxIcon.Information);
                            return 3;
                        }
                        LaunchAppWindow();
                        return 0;
                    }
                    try
                    {
                        // Re-check inside mutex so concurrent launches never spawn duplicate server.py processes
                        if (!IsPortListening(ServerPort) && !WaitForServerPort(2500, null))
                        {
                            string err;
                            Process p = StartServerProcess(out err);
                            if (p != null)
                            {
                                WaitForServerPort(12000, p);
                            }
                        }
                    }
                    finally
                    {
                        if (acquired)
                        {
                            try { startMutex.ReleaseMutex(); } catch { }
                        }
                    }
                }
            }
            if (!IsPortListening(ServerPort))
            {
                ShowTrayNotice("My Computer 后台服务尚未就绪（127.0.0.1:19800 未监听），请右键托盘图标点击「重启后台服务」后重试。", MessageBoxIcon.Warning);
                return 2;
            }
            LaunchAppWindow();
            return 0;
        }

        internal static bool EnsureServerReadyAndLaunch()
        {
            return EnsureServerReadyAndLaunchCode() == 0;
        }

        internal static void LaunchAppWindow()
        {
            try
            {
                string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string dataDir = Path.Combine(localAppData, "MyComputer");
                string profileDir = Path.Combine(dataDir, "edge_profile");
                Directory.CreateDirectory(profileDir);

                // Clear stale Edge favicon cache if older than MyComputer.ico so taskbar/titlebar icon updates immediately
                try
                {
                    string icoPath = ResolveIconPath();
                    string favPath = Path.Combine(profileDir, "Default", "Favicons");
                    if (!string.IsNullOrEmpty(icoPath) && File.Exists(favPath) && File.GetLastWriteTimeUtc(favPath) < File.GetLastWriteTimeUtc(icoPath))
                    {
                        File.Delete(favPath);
                        string favJournal = favPath + "-journal";
                        if (File.Exists(favJournal)) File.Delete(favJournal);
                    }
                }
                catch { }

                string edgeArgs = string.Format(
                    "--app={0} --user-data-dir=\"{1}\" --window-size=1120,760",
                    AppUrl,
                    profileDir
                );

                string[] edgeCandidates = new string[]
                {
                    @"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    @"C:\Program Files\Microsoft\Edge\Application\msedge.exe"
                };

                foreach (string edge in edgeCandidates)
                {
                    if (File.Exists(edge))
                    {
                        int edgePid = 0;
                        using (Process edgeProc = Process.Start(new ProcessStartInfo
                        {
                            FileName = edge,
                            Arguments = edgeArgs,
                            UseShellExecute = false
                        }))
                        {
                            if (edgeProc != null)
                            {
                                try { edgePid = edgeProc.Id; } catch { }
                            }
                        }
                        ApplyAppWindowIconAsync(edgePid);
                        return;
                    }
                }

                Process.Start(new ProcessStartInfo
                {
                    FileName = AppUrl,
                    UseShellExecute = true
                });
            }
            catch
            {
            }
        }

        internal static bool IsPortListening(int port)
        {
            try
            {
                using (TcpClient c = new TcpClient())
                {
                    IAsyncResult ar = c.BeginConnect("127.0.0.1", port, null, null);
                    bool ok = ar.AsyncWaitHandle.WaitOne(250);
                    if (ok && c.Connected)
                    {
                        c.EndConnect(ar);
                        return true;
                    }
                }
            }
            catch
            {
            }
            return false;
        }

        internal static string ReadLocalToken()
        {
            try
            {
                string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string tokPath = Path.Combine(localAppData, "MyComputer", "local_token");
                if (File.Exists(tokPath))
                {
                    return File.ReadAllText(tokPath, Encoding.UTF8).Trim();
                }
            }
            catch
            {
            }
            return "";
        }

        internal static string HttpRequest(string method, string path, string jsonBody)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(AppUrl + path);
                req.Method = method;
                req.Timeout = 5000;
                req.Proxy = null;
                string tok = ReadLocalToken();
                if (!string.IsNullOrEmpty(tok))
                {
                    req.Headers["X-Local-Token"] = tok;
                }
                if (jsonBody != null)
                {
                    byte[] bytes = Encoding.UTF8.GetBytes(jsonBody);
                    req.ContentType = "application/json; charset=utf-8";
                    req.ContentLength = bytes.Length;
                    using (Stream s = req.GetRequestStream())
                    {
                        s.Write(bytes, 0, bytes.Length);
                    }
                }
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    return sr.ReadToEnd();
                }
            }
            catch
            {
                return "";
            }
        }

        internal static bool IsAutoStartEnabled()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunRegKey, false))
                {
                    return key != null && key.GetValue(RunRegName) != null;
                }
            }
            catch
            {
                return false;
            }
        }

        internal static void SetAutoStart(bool enable)
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(RunRegKey, true))
                {
                    if (key == null) return;
                    if (enable)
                    {
                        string val = string.Format("\"{0}\" --silent-start", Application.ExecutablePath);
                        key.SetValue(RunRegName, val);
                    }
                    else
                    {
                        key.DeleteValue(RunRegName, false);
                    }
                }
            }
            catch
            {
            }
        }

        private class TrayContext : ApplicationContext
        {
            private readonly NotifyIcon _tray;
            private readonly System.Windows.Forms.Timer _statusTimer;
            private readonly ToolStripMenuItem _statusItem;
            private readonly ToolStripMenuItem _autoStartItem;
            private readonly object _serverLock = new object();
            private Process _serverProc;
            private int _downTicks = 0;
            private int _pollingStatus = 0;
            private int _openingWindow = 0;

            public TrayContext(bool silentStart)
            {
                if (silentStart)
                {
                    ThreadPool.QueueUserWorkItem(_ => EnsureServerRunning(false));
                }

                ContextMenuStrip menu = new ContextMenuStrip();
                _statusItem = new ToolStripMenuItem("My Computer · 正在连接...");
                _statusItem.Enabled = false;
                menu.Items.Add(_statusItem);
                menu.Items.Add(new ToolStripSeparator());

                ToolStripMenuItem openItem = new ToolStripMenuItem("打开 My Computer");
                openItem.Font = new Font(openItem.Font, FontStyle.Bold);
                openItem.Click += (s, e) => OpenAppWindowSafe();
                menu.Items.Add(openItem);

                ToolStripMenuItem edgeKvmItem = new ToolStripMenuItem("边缘穿越键鼠共享（默认关，Esc/F12退出）");
                edgeKvmItem.CheckOnClick = true;
                edgeKvmItem.Checked = false;
                edgeKvmItem.Click += (s, e) =>
                {
                    bool en = edgeKvmItem.Checked;
                    ThreadPool.QueueUserWorkItem(_ => HttpRequest("POST", "/api/geek/kvm", en ? "{\"edgeEnabled\":true}" : "{\"edgeEnabled\":false}"));
                };
                menu.Items.Add(edgeKvmItem);

                ToolStripMenuItem kvmItem = new ToolStripMenuItem("手动切换键鼠控手机（Ctrl+Alt+M）");
                kvmItem.Click += (s, e) => ThreadPool.QueueUserWorkItem(_ => HttpRequest("POST", "/api/geek/kvm", "{}"));
                menu.Items.Add(kvmItem);

                ToolStripMenuItem ringItem = new ToolStripMenuItem("响铃查找手机（声音+震动）");
                ringItem.Click += (s, e) => ThreadPool.QueueUserWorkItem(_ => HttpRequest("POST", "/api/ring", "{\"action\":\"start\",\"silent\":false}"));
                menu.Items.Add(ringItem);

                ToolStripMenuItem vibrateItem = new ToolStripMenuItem("静音震动查找手机");
                vibrateItem.Click += (s, e) => ThreadPool.QueueUserWorkItem(_ => HttpRequest("POST", "/api/ring", "{\"action\":\"start\",\"silent\":true}"));
                menu.Items.Add(vibrateItem);

                ToolStripMenuItem syncPhotoItem = new ToolStripMenuItem("一键同步最新 12 张照片");
                syncPhotoItem.Click += (s, e) => ThreadPool.QueueUserWorkItem(_ => HttpRequest("POST", "/api/geek/sync_photos", "{\"limit\":12}"));
                menu.Items.Add(syncPhotoItem);

                menu.Items.Add(new ToolStripSeparator());

                string dataDir = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string baseDataDir = string.IsNullOrEmpty(dataDir) ? GetRootDir() : Path.Combine(dataDir, "MyComputer");

                ToolStripMenuItem recvDirItem = new ToolStripMenuItem("打开接收文件目录");
                recvDirItem.Click += (s, e) => OpenFolder(Path.Combine(baseDataDir, "received_files"));
                menu.Items.Add(recvDirItem);

                ToolStripMenuItem photoDirItem = new ToolStripMenuItem("打开同步相册目录");
                photoDirItem.Click += (s, e) => OpenFolder(Path.Combine(baseDataDir, "synced_photos"));
                menu.Items.Add(photoDirItem);

                menu.Items.Add(new ToolStripSeparator());

                _autoStartItem = new ToolStripMenuItem("开机自动启动");
                _autoStartItem.CheckOnClick = true;
                _autoStartItem.Checked = IsAutoStartEnabled();
                _autoStartItem.Click += (s, e) => SetAutoStart(_autoStartItem.Checked);
                menu.Items.Add(_autoStartItem);

                ToolStripMenuItem restartItem = new ToolStripMenuItem("重启后台服务");
                restartItem.Click += (s, e) =>
                {
                    ThreadPool.QueueUserWorkItem(_ =>
                    {
                        lock (_serverLock)
                        {
                            try
                            {
                                if (_serverProc != null)
                                {
                                    if (!_serverProc.HasExited)
                                    {
                                        _serverProc.Kill();
                                        _serverProc.WaitForExit(1500);
                                    }
                                    _serverProc.Dispose();
                                }
                            }
                            catch { }
                            _serverProc = null;
                        }
                        EnsureServerRunning(true);
                        RefreshTrayStatus();
                    });
                };
                menu.Items.Add(restartItem);

                ToolStripMenuItem exitItem = new ToolStripMenuItem("退出 My Computer");
                exitItem.Click += (s, e) => ExitCleanly();
                menu.Items.Add(exitItem);

                Icon appIcon = LoadAppIcon();
                _tray = new NotifyIcon
                {
                    Icon = appIcon,
                    Text = "My Computer · 跨端协同与无线副屏",
                    ContextMenuStrip = menu,
                    Visible = true
                };
                _tray.DoubleClick += (s, e) => OpenAppWindowSafe();

                _statusTimer = new System.Windows.Forms.Timer { Interval = 4000 };
                _statusTimer.Tick += (s, e) => RefreshTrayStatus();
                _statusTimer.Start();
                RefreshTrayStatus();

                if (!silentStart)
                {
                    OpenAppWindowSafe();
                }
            }

            private void OpenAppWindowSafe()
            {
                if (Interlocked.CompareExchange(ref _openingWindow, 1, 0) != 0)
                {
                    return;
                }
                ThreadPool.QueueUserWorkItem(_ =>
                {
                    try
                    {
                        bool errorShown = false;
                        if (!IsServerHttpReady())
                        {
                            EnsureServerRunning(true, out errorShown);
                        }
                        if (IsServerHttpReady() || IsPortListening(ServerPort))
                        {
                            LaunchAppWindow();
                        }
                        else if (!errorShown)
                        {
                            ShowTrayNotice("My Computer 后台服务启动超时（127.0.0.1:19800 未监听），请右键托盘图标点击「重启后台服务」后重试。", MessageBoxIcon.Warning);
                        }
                    }
                    finally
                    {
                        Interlocked.Exchange(ref _openingWindow, 0);
                    }
                });
            }

            private Icon LoadAppIcon()
            {
                try
                {
                    string ico = Path.Combine(GetRootDir(), "desktop", "MyComputer.ico");
                    if (File.Exists(ico))
                    {
                        return new Icon(ico);
                    }
                    return Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;
                }
                catch
                {
                    return SystemIcons.Application;
                }
            }

            private void EnsureServerRunning(bool showErrorDialog)
            {
                bool unused;
                EnsureServerRunning(showErrorDialog, out unused);
            }

            private void EnsureServerRunning(bool showErrorDialog, out bool errorShown)
            {
                errorShown = false;
                string pendingNotice = null;
                MessageBoxIcon pendingIcon = MessageBoxIcon.Information;
                lock (_serverLock)
                {
                    if (IsServerHttpReady())
                    {
                        _downTicks = 0;
                        return;
                    }
                    bool acquired = false;
                    bool dummyCreated;
                    using (Mutex startMutex = OpenOrCreateSharedMutex(ServerStartMutexName, false, out dummyCreated))
                    {
                        try
                        {
                            acquired = startMutex.WaitOne(3500);
                        }
                        catch (AbandonedMutexException)
                        {
                            acquired = true;
                        }
                        if (!acquired)
                        {
                            if (!WaitForServerPort(2500, null) && !IsServerHttpReady() && showErrorDialog)
                            {
                                errorShown = true;
                                pendingNotice = "My Computer 后台服务正在启动或等待互斥锁超时，请稍候重试。";
                                pendingIcon = MessageBoxIcon.Information;
                            }
                        }
                        else
                        {
                            try
                            {
                                if (IsServerHttpReady() || IsPortListening(ServerPort))
                                {
                                    _downTicks = 0;
                                    return;
                                }
                                string errMsg;
                                Process proc = StartServerProcess(out errMsg);
                                if (proc == null)
                                {
                                    if (showErrorDialog && !string.IsNullOrEmpty(errMsg))
                                    {
                                        errorShown = true;
                                        pendingNotice = errMsg;
                                        pendingIcon = MessageBoxIcon.Warning;
                                    }
                                }
                                else
                                {
                                    _serverProc = proc;
                                }
                            }
                            finally
                            {
                                if (acquired)
                                {
                                    try { startMutex.ReleaseMutex(); } catch { }
                                }
                            }
                        }
                    }
                    if (pendingNotice == null && _serverProc != null && WaitForServerPort(15000, _serverProc))
                    {
                        _downTicks = 0;
                    }
                }
                if (pendingNotice != null)
                {
                    ShowTrayNotice(pendingNotice, pendingIcon);
                }
            }

            private void RefreshTrayStatus()
            {
                if (Interlocked.CompareExchange(ref _pollingStatus, 1, 0) != 0)
                {
                    return;
                }
                ThreadPool.QueueUserWorkItem(_ =>
                {
                    try
                    {
                        string json = HttpRequest("GET", "/api/state", null);
                        if (string.IsNullOrEmpty(json))
                        {
                            if (!IsPortListening(ServerPort))
                            {
                                int ticks = Interlocked.Increment(ref _downTicks);
                                if (ticks >= 2 && Monitor.TryEnter(_serverLock))
                                {
                                    try
                                    {
                                        Interlocked.Exchange(ref _downTicks, 0);
                                        EnsureServerRunning(false);
                                    }
                                    finally
                                    {
                                        Monitor.Exit(_serverLock);
                                    }
                                }
                            }
                            return;
                        }
                        Interlocked.Exchange(ref _downTicks, 0);
                        bool online = false;
                        bool authExpired = false;
                        string dev = "未配对设备";
                        string batStr = "";
                        try
                        {
                            JavaScriptSerializer serializer = new JavaScriptSerializer();
                            Dictionary<string, object> state = serializer.Deserialize<Dictionary<string, object>>(json);
                            if (state != null)
                            {
                                object v;
                                if (state.TryGetValue("online", out v) && v is bool) online = (bool)v;
                                if (state.TryGetValue("authExpired", out v) && v is bool) authExpired = (bool)v;
                                if (state.TryGetValue("deviceName", out v) && v != null)
                                {
                                    string s = Convert.ToString(v).Trim();
                                    if (!string.IsNullOrEmpty(s)) dev = s;
                                }
                                if (state.TryGetValue("battery", out v) && v != null)
                                {
                                    int b;
                                    if (int.TryParse(Convert.ToString(v), out b) && b >= 0 && b <= 100)
                                    {
                                        batStr = " · " + b + "%";
                                    }
                                }
                            }
                        }
                        catch
                        {
                            online = json.Contains("\"online\": true") || json.Contains("\"online\":true");
                            authExpired = json.Contains("\"authExpired\": true") || json.Contains("\"authExpired\":true");
                        }
                        string label;
                        if (online)
                        {
                            label = dev + " · 在线" + batStr;
                        }
                        else if (authExpired)
                        {
                            label = dev + " · 配对失效";
                        }
                        else
                        {
                            label = dev + " · 离线";
                        }
                        string tip = "My Computer - " + label;
                        if (tip.Length > 63) tip = tip.Substring(0, 63);
                        try
                        {
                            if (_statusItem != null && _statusItem.Owner != null && !_statusItem.Owner.IsDisposed)
                            {
                                _statusItem.Owner.BeginInvoke((Action)(() =>
                                {
                                    if (_tray != null) _tray.Text = tip;
                                    if (_statusItem != null) _statusItem.Text = label;
                                }));
                            }
                        }
                        catch { }
                    }
                    finally
                    {
                        Interlocked.Exchange(ref _pollingStatus, 0);
                    }
                });
            }

            private void OpenFolder(string path)
            {
                try
                {
                    Directory.CreateDirectory(path);
                    Process.Start(new ProcessStartInfo { FileName = path, UseShellExecute = true });
                }
                catch
                {
                }
            }

            private void ExitCleanly()
            {
                try
                {
                    _statusTimer.Stop();
                    _tray.Visible = false;
                    _tray.Dispose();
                    lock (_serverLock)
                    {
                        if (_serverProc != null)
                        {
                            try
                            {
                                if (!_serverProc.HasExited)
                                {
                                    _serverProc.Kill();
                                    _serverProc.WaitForExit(1500);
                                }
                            }
                            catch
                            {
                            }
                            try
                            {
                                _serverProc.Dispose();
                            }
                            catch
                            {
                            }
                            _serverProc = null;
                        }
                    }
                }
                catch
                {
                }
                Application.Exit();
            }
        }
    }
}
