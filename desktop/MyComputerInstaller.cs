using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("My Computer Setup")]
[assembly: AssemblyDescription("My Computer Windows Standalone Installer")]
[assembly: AssemblyCompany("My Computer")]
[assembly: AssemblyProduct("My Computer")]
[assembly: AssemblyVersion("2.2.4.0")]
[assembly: AssemblyFileVersion("2.2.4.0")]

namespace MyComputerInstallerApp
{
    internal static class Program
    {
        private const string AppName = "My Computer";
        private const string AppVersion = "2.2.4";
        private const string PayloadResourceName = "MyComputerPayload.zip";
        private const string RunRegKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        private const string UninstallRegKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\MyComputer";
        private const string RunRegName = "MyComputer";

        private static string ResolveSystemDirectory()
        {
            if (!string.IsNullOrWhiteSpace(Environment.SystemDirectory))
                return Environment.SystemDirectory.Trim();
            string sysRoot = Environment.GetEnvironmentVariable("SystemRoot");
            return Path.Combine(!string.IsNullOrWhiteSpace(sysRoot) ? sysRoot.Trim() : @"C:\Windows", "System32");
        }

        [STAThread]
        private static int Main(string[] args)
        {
            bool unattended = false;
            bool uninstall = false;
            bool purgeData = false;
            bool noShortcuts = false;
            bool noAutoStart = false;
            bool noLaunch = false;
            string customDir = null;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i] ?? "";
                if (a.Equals("--silent", StringComparison.OrdinalIgnoreCase) || a.Equals("/S", StringComparison.OrdinalIgnoreCase))
                    unattended = true;
                else if (a.Equals("--uninstall", StringComparison.OrdinalIgnoreCase))
                    uninstall = true;
                else if (a.Equals("--purge", StringComparison.OrdinalIgnoreCase))
                    purgeData = true;
                else if (a.Equals("--no-shortcuts", StringComparison.OrdinalIgnoreCase))
                    noShortcuts = true;
                else if (a.Equals("--no-autostart", StringComparison.OrdinalIgnoreCase))
                    noAutoStart = true;
                else if (a.Equals("--no-launch", StringComparison.OrdinalIgnoreCase))
                    noLaunch = true;
                else if (a.Equals("--dir", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                    customDir = args[++i];
            }

            if (uninstall)
            {
                string dir = string.IsNullOrWhiteSpace(customDir)
                    ? (Path.GetDirectoryName(Application.ExecutablePath) ?? DefaultInstallDir())
                    : customDir;
                return RunUninstall(dir, unattended, purgeData);
            }

            if (unattended)
            {
                string dir = string.IsNullOrWhiteSpace(customDir) ? DefaultInstallDir() : customDir;
                try
                {
                    PerformInstall(dir, !noShortcuts, !noShortcuts, !noAutoStart, !noLaunch, null);
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine("Install failed: " + ex.Message);
                    return 1;
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new InstallerForm(string.IsNullOrWhiteSpace(customDir) ? DefaultInstallDir() : customDir));
            return 0;
        }

        internal static string DefaultInstallDir()
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(local, "Programs", "MyComputer");
        }

        internal static void StopRunningInstances(string installDir)
        {
            string normDir = string.IsNullOrEmpty(installDir)
                ? ""
                : Path.GetFullPath(installDir).TrimEnd('\\') + "\\";
            try
            {
                foreach (Process p in Process.GetProcessesByName("My Computer"))
                {
                    try
                    {
                        if (!string.IsNullOrEmpty(normDir))
                        {
                            string exe = p.MainModule != null ? p.MainModule.FileName : "";
                            if (!string.IsNullOrEmpty(exe) && !exe.StartsWith(normDir, StringComparison.OrdinalIgnoreCase))
                            {
                                continue;
                            }
                        }
                        p.Kill();
                        p.WaitForExit(2000);
                    }
                    catch { }
                }
            }
            catch { }

            if (!string.IsNullOrEmpty(normDir))
            {
                foreach (string procName in new[] { "pythonw", "python" })
                {
                    try
                    {
                        foreach (Process p in Process.GetProcessesByName(procName))
                        {
                            try
                            {
                                string exe = p.MainModule != null ? p.MainModule.FileName : "";
                                if (!string.IsNullOrEmpty(exe) && exe.StartsWith(normDir, StringComparison.OrdinalIgnoreCase))
                                {
                                    p.Kill();
                                    p.WaitForExit(2000);
                                }
                            }
                            catch { }
                        }
                    }
                    catch { }
                }
            }
            Thread.Sleep(250);
        }

        internal static void CreateShortcut(string shortcutPath, string targetPath, string arguments, string workingDir, string iconPath, string description)
        {
            try
            {
                string dir = Path.GetDirectoryName(shortcutPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return;
                object shell = Activator.CreateInstance(shellType);
                object shortcut = shellType.InvokeMember(
                    "CreateShortcut",
                    BindingFlags.InvokeMethod,
                    null,
                    shell,
                    new object[] { shortcutPath }
                );
                Type scType = shortcut.GetType();
                scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { targetPath });
                if (!string.IsNullOrEmpty(arguments))
                    scType.InvokeMember("Arguments", BindingFlags.SetProperty, null, shortcut, new object[] { arguments });
                if (!string.IsNullOrEmpty(workingDir))
                    scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workingDir });
                if (!string.IsNullOrEmpty(iconPath) && File.Exists(iconPath))
                    scType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] { iconPath });
                if (!string.IsNullOrEmpty(description))
                    scType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { description });
                scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            }
            catch { }
        }

        internal static void PerformInstall(
            string installDir,
            bool desktopShortcut,
            bool startMenuShortcut,
            bool autoStart,
            bool launchAfter,
            Action<int, string> onProgress)
        {
            if (onProgress != null) onProgress(5, "正在检查运行中的旧实例...");
            StopRunningInstances(installDir);

            Directory.CreateDirectory(installDir);
            string fullRoot = Path.GetFullPath(installDir);
            string trimmedRoot = fullRoot.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            if (!fullRoot.EndsWith(Path.DirectorySeparatorChar.ToString()))
                fullRoot += Path.DirectorySeparatorChar;
            string runTag = Guid.NewGuid().ToString("N").Substring(0, 8);
            string stagingDir = trimmedRoot + ".staging_" + runTag;
            string backupDir = trimmedRoot + ".backup_" + runTag;
            List<string> stagedRelFiles = new List<string>();
            List<string> backedUpRelFiles = new List<string>();
            List<string> newlyAddedRelFiles = new List<string>();

            try
            {
                Directory.CreateDirectory(stagingDir);
                string fullStaging = Path.GetFullPath(stagingDir);
                if (!fullStaging.EndsWith(Path.DirectorySeparatorChar.ToString()))
                    fullStaging += Path.DirectorySeparatorChar;

                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream payloadStream = asm.GetManifestResourceStream(PayloadResourceName))
                {
                    if (payloadStream == null)
                        throw new InvalidOperationException("安装包内嵌资源缺失，请重新下载完整安装包。");

                    using (ZipArchive archive = new ZipArchive(payloadStream, ZipArchiveMode.Read))
                    {
                        int total = Math.Max(1, archive.Entries.Count);
                        int done = 0;

                        foreach (ZipArchiveEntry entry in archive.Entries)
                        {
                            string rel = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                            string stagePath = Path.GetFullPath(Path.Combine(stagingDir, rel));
                            if (!stagePath.StartsWith(fullStaging, StringComparison.OrdinalIgnoreCase))
                                continue;
                            string destCheck = Path.GetFullPath(Path.Combine(installDir, rel));
                            if (!destCheck.StartsWith(fullRoot, StringComparison.OrdinalIgnoreCase))
                                continue;

                            if (string.IsNullOrEmpty(entry.Name))
                            {
                                Directory.CreateDirectory(stagePath);
                            }
                            else
                            {
                                string parent = Path.GetDirectoryName(stagePath);
                                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                                using (Stream src = entry.Open())
                                using (FileStream dst = new FileStream(stagePath, FileMode.Create, FileAccess.Write, FileShare.None))
                                {
                                    src.CopyTo(dst);
                                }
                                stagedRelFiles.Add(rel);
                            }
                            done++;
                            if (onProgress != null && (done % 4 == 0 || done == total))
                            {
                                int pct = 10 + (int)(done * 55.0 / total);
                                onProgress(pct, string.Format("正在校验并暂存文件 ({0}/{1})...", done, total));
                            }
                        }
                    }
                }

                // Atomic commit with backup & rollback so an interrupted upgrade never leaves half-installed files
                Directory.CreateDirectory(backupDir);
                int commitTotal = Math.Max(1, stagedRelFiles.Count);
                int committed = 0;
                try
                {
                    foreach (string rel in stagedRelFiles)
                    {
                        string srcPath = Path.Combine(stagingDir, rel);
                        string dstPath = Path.Combine(installDir, rel);
                        string dstParent = Path.GetDirectoryName(dstPath);
                        if (!string.IsNullOrEmpty(dstParent)) Directory.CreateDirectory(dstParent);

                        if (File.Exists(dstPath))
                        {
                            string bakPath = Path.Combine(backupDir, rel);
                            string bakParent = Path.GetDirectoryName(bakPath);
                            if (!string.IsNullOrEmpty(bakParent)) Directory.CreateDirectory(bakParent);
                            File.Copy(dstPath, bakPath, true);
                            backedUpRelFiles.Add(rel);
                            File.Copy(srcPath, dstPath, true);
                        }
                        else
                        {
                            File.Copy(srcPath, dstPath, true);
                            newlyAddedRelFiles.Add(rel);
                        }
                        committed++;
                        if (onProgress != null && (committed % 4 == 0 || committed == commitTotal))
                        {
                            int pct = 65 + (int)(committed * 20.0 / commitTotal);
                            onProgress(pct, string.Format("正在写入安装目录 ({0}/{1})...", committed, commitTotal));
                        }
                    }
                }
                catch
                {
                    // Best-effort rollback of already-written files
                    foreach (string rel in backedUpRelFiles)
                    {
                        try
                        {
                            string bakPath = Path.Combine(backupDir, rel);
                            string dstPath = Path.Combine(installDir, rel);
                            if (File.Exists(bakPath)) File.Copy(bakPath, dstPath, true);
                        }
                        catch { }
                    }
                    foreach (string rel in newlyAddedRelFiles)
                    {
                        try
                        {
                            string dstPath = Path.Combine(installDir, rel);
                            if (File.Exists(dstPath)) File.Delete(dstPath);
                        }
                        catch { }
                    }
                    throw;
                }
            }
            finally
            {
                try { if (Directory.Exists(stagingDir)) Directory.Delete(stagingDir, true); } catch { }
                try { if (Directory.Exists(backupDir)) Directory.Delete(backupDir, true); } catch { }
            }

            string mainExe = Path.Combine(installDir, "My Computer.exe");
            string iconPath = Path.Combine(installDir, "desktop", "MyComputer.ico");
            string uninstallExe = Path.Combine(installDir, "Uninstall.exe");

            if (onProgress != null) onProgress(88, "正在配置卸载程序与系统注册...");
            try
            {
                string selfExe = Application.ExecutablePath;
                if (!string.Equals(Path.GetFullPath(selfExe), Path.GetFullPath(uninstallExe), StringComparison.OrdinalIgnoreCase))
                {
                    File.Copy(selfExe, uninstallExe, true);
                }
            }
            catch { }

            string cleanInstallDir = Path.GetFullPath(installDir).TrimEnd('\\', '/');
            try
            {
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(UninstallRegKey))
                {
                    if (key != null)
                    {
                        key.SetValue("DisplayName", AppName);
                        key.SetValue("DisplayVersion", AppVersion);
                        key.SetValue("Publisher", "My Computer");
                        key.SetValue("InstallLocation", cleanInstallDir);
                        if (File.Exists(iconPath)) key.SetValue("DisplayIcon", iconPath);
                        key.SetValue("UninstallString", string.Format("\"{0}\" --uninstall --dir \"{1}\"", uninstallExe, cleanInstallDir));
                        key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                        key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                        key.SetValue("EstimatedSize", 26000, RegistryValueKind.DWord);
                    }
                }
            }
            catch { }

            if (onProgress != null) onProgress(93, "正在创建快捷方式与开机自启...");
            if (desktopShortcut)
            {
                string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                CreateShortcut(
                    Path.Combine(desktop, "My Computer.lnk"),
                    mainExe,
                    "",
                    installDir,
                    iconPath,
                    "My Computer 跨端协同与平板无线副屏"
                );
            }

            if (startMenuShortcut)
            {
                string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                string menuDir = Path.Combine(programs, "My Computer");
                CreateShortcut(
                    Path.Combine(menuDir, "My Computer.lnk"),
                    mainExe,
                    "",
                    installDir,
                    iconPath,
                    "My Computer 跨端协同与平板无线副屏"
                );
                CreateShortcut(
                    Path.Combine(menuDir, "卸载 My Computer.lnk"),
                    uninstallExe,
                    string.Format("--uninstall --dir \"{0}\"", cleanInstallDir),
                    cleanInstallDir,
                    iconPath,
                    "卸载 My Computer"
                );
            }

            try
            {
                using (RegistryKey runKey = Registry.CurrentUser.CreateSubKey(RunRegKey))
                {
                    if (runKey != null)
                    {
                        if (autoStart)
                            runKey.SetValue(RunRegName, string.Format("\"{0}\" --silent-start", mainExe));
                        else
                            runKey.DeleteValue(RunRegName, false);
                    }
                }
            }
            catch { }

            if (onProgress != null) onProgress(100, "安装完成！");

            if (launchAfter && File.Exists(mainExe))
            {
                try
                {
                    Process.Start(new ProcessStartInfo
                    {
                        FileName = mainExe,
                        WorkingDirectory = installDir,
                        UseShellExecute = true
                    });
                }
                catch { }
            }
        }

        private static string CleanupFirewallRules(bool silent)
        {
            string[] rules = new[]
            {
                "My Computer Python Runtime",
                "My Computer Companion TCP 19801",
                "My Computer Companion TCP 19802",
                "My Computer Companion UDP 19814",
                "My Computer Discovery UDP 19812",
            };
            System.Collections.Generic.List<string> existing = new System.Collections.Generic.List<string>();
            string sysDir = !string.IsNullOrWhiteSpace(Environment.SystemDirectory)
                ? Environment.SystemDirectory.Trim()
                : Path.Combine(!string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("SystemRoot"))
                    ? Environment.GetEnvironmentVariable("SystemRoot").Trim()
                    : @"C:\Windows", "System32");
            string netshExe = Path.Combine(sysDir, "netsh.exe");
            string cmdExe = Path.Combine(sysDir, "cmd.exe");
            foreach (string rule in rules)
            {
                try
                {
                    using (Process chk = Process.Start(new ProcessStartInfo
                    {
                        FileName = netshExe,
                        Arguments = string.Format("advfirewall firewall show rule name=\"{0}\"", rule),
                        CreateNoWindow = true,
                        UseShellExecute = false
                    }))
                    {
                        if (chk != null && chk.WaitForExit(3000) && chk.ExitCode == 0)
                        {
                            existing.Add(rule);
                        }
                    }
                }
                catch { }
            }
            if (existing.Count == 0) return "";

            System.Text.StringBuilder batch = new System.Text.StringBuilder();
            for (int i = 0; i < existing.Count; i++)
            {
                if (i > 0) batch.Append(" & ");
                batch.AppendFormat("\"{0}\" advfirewall firewall delete rule name=\"{1}\" >nul 2>&1", netshExe, existing[i]);
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo
                {
                    FileName = cmdExe,
                    Arguments = "/c \"" + batch.ToString() + "\"",
                    Verb = "runas",
                    WindowStyle = ProcessWindowStyle.Hidden,
                    UseShellExecute = true
                };
                using (Process p = Process.Start(psi))
                {
                    if (p == null)
                    {
                        string warn = "未能启动提权进程以清理以下防火墙规则：\n- "
                            + string.Join("\n- ", existing.ToArray());
                        if (!silent)
                        {
                            MessageBox.Show(warn, "防火墙规则清理提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        }
                        else
                        {
                            Console.Error.WriteLine(warn);
                        }
                        return warn;
                    }
                    bool exited = p.WaitForExit(15000);
                    if (!exited || !p.HasExited)
                    {
                        string warn = "清理以下防火墙规则超时（15 秒内未退出）：\n- "
                            + string.Join("\n- ", existing.ToArray());
                        if (!silent)
                        {
                            MessageBox.Show(warn, "防火墙规则清理提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        }
                        else
                        {
                            Console.Error.WriteLine(warn);
                        }
                        return warn;
                    }
                    if (p.ExitCode != 0)
                    {
                        string warn = "未能自动清理以下防火墙规则（退出码：" + p.ExitCode + "）：\n- "
                            + string.Join("\n- ", existing.ToArray());
                        if (!silent)
                        {
                            MessageBox.Show(warn, "防火墙规则清理提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        }
                        else
                        {
                            Console.Error.WriteLine(warn);
                        }
                        return warn;
                    }
                }
                return "";
            }
            catch (Exception ex)
            {
                string warn = "未能自动清理以下防火墙规则（需管理员权限或已取消 UAC 授权）：\n- "
                    + string.Join("\n- ", existing.ToArray())
                    + "\n\n原因：" + ex.Message;
                if (!silent)
                {
                    MessageBox.Show(warn, "防火墙规则清理提示", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
                else
                {
                    Console.Error.WriteLine(warn);
                }
                return warn;
            }
        }

        internal static int RunUninstall(string installDir, bool silent, bool purgeData)
        {
            if (!silent)
            {
                Application.EnableVisualStyles();
                using (Form dlg = new Form())
                {
                    dlg.Text = "卸载 My Computer";
                    dlg.ClientSize = new Size(440, 178);
                    dlg.FormBorderStyle = FormBorderStyle.FixedDialog;
                    dlg.MaximizeBox = false;
                    dlg.MinimizeBox = false;
                    dlg.StartPosition = FormStartPosition.CenterScreen;
                    dlg.Font = new Font("Microsoft YaHei UI", 9.5f);

                    Label msg = new Label
                    {
                        Text = "确定要卸载 My Computer 吗？\n\n已配对记录与接收文件默认保留，不会误删您的个人文件。",
                        Location = new Point(20, 18),
                        Size = new Size(400, 60)
                    };
                    CheckBox chkPurge = new CheckBox
                    {
                        Text = "同时清理内置浏览器缓存目录（%LOCALAPPDATA%\\MyComputer\\edge_profile）",
                        Location = new Point(20, 86),
                        Size = new Size(405, 28),
                        Checked = purgeData
                    };
                    Button btnOk = new Button
                    {
                        Text = "确认卸载",
                        DialogResult = DialogResult.Yes,
                        Location = new Point(242, 128),
                        Size = new Size(86, 30)
                    };
                    Button btnCancel = new Button
                    {
                        Text = "取消",
                        DialogResult = DialogResult.Cancel,
                        Location = new Point(336, 128),
                        Size = new Size(84, 30)
                    };
                    dlg.Controls.AddRange(new Control[] { msg, chkPurge, btnOk, btnCancel });
                    dlg.AcceptButton = btnOk;
                    dlg.CancelButton = btnCancel;
                    if (dlg.ShowDialog() != DialogResult.Yes) return 0;
                    purgeData = chkPurge.Checked;
                }
            }

            StopRunningInstances(installDir);
            string fwWarn = CleanupFirewallRules(silent);

            if (purgeData)
            {
                try
                {
                    string edgeProfile = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                        "MyComputer",
                        "edge_profile"
                    );
                    if (Directory.Exists(edgeProfile)) Directory.Delete(edgeProfile, true);
                }
                catch { }
            }

            try
            {
                using (RegistryKey runKey = Registry.CurrentUser.OpenSubKey(RunRegKey, true))
                {
                    if (runKey != null) runKey.DeleteValue(RunRegName, false);
                }
            }
            catch { }

            try { Registry.CurrentUser.DeleteSubKeyTree(UninstallRegKey, false); } catch { }

            try
            {
                string desktopLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "My Computer.lnk");
                if (File.Exists(desktopLnk)) File.Delete(desktopLnk);
            }
            catch { }

            try
            {
                string menuDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "My Computer");
                if (Directory.Exists(menuDir)) Directory.Delete(menuDir, true);
            }
            catch { }

            // Clean up pinned Virtual Display Driver self-signed certificate if installed (elevate if present)
            const string vddCertThumbprint = "3CF8CF26D8BA266C3A483AB7D26D4A818E317D76";
            bool hasTrustedPub = false;
            bool hasRoot = false;
            foreach (StoreName storeName in new[] { StoreName.TrustedPublisher, StoreName.Root })
            {
                try
                {
                    using (X509Store store = new X509Store(storeName, StoreLocation.LocalMachine))
                    {
                        store.Open(OpenFlags.ReadOnly);
                        X509Certificate2Collection matches = store.Certificates.Find(
                            X509FindType.FindByThumbprint, vddCertThumbprint, false);
                        if (matches.Count > 0)
                        {
                            if (storeName == StoreName.TrustedPublisher) hasTrustedPub = true;
                            else hasRoot = true;
                        }
                    }
                }
                catch { }
            }
            string certWarn = "";
            if (!string.IsNullOrEmpty(vddCertThumbprint) && (hasTrustedPub || hasRoot))
            {
                try
                {
                    string sysDir = ResolveSystemDirectory();
                    string certutilExe = Path.Combine(sysDir, "certutil.exe");
                    string cmdExe = Path.Combine(sysDir, "cmd.exe");
                    StringBuilder certCmd = new StringBuilder("set rc=0");
                    if (hasTrustedPub)
                    {
                        certCmd.AppendFormat(" & (\"{0}\" -delstore TrustedPublisher {1} >nul 2>&1 || set rc=1)", certutilExe, vddCertThumbprint);
                    }
                    if (hasRoot)
                    {
                        certCmd.AppendFormat(" & (\"{0}\" -delstore Root {1} >nul 2>&1 || set rc=1)", certutilExe, vddCertThumbprint);
                    }
                    certCmd.Append(" & exit /b !rc!");
                    using (Process p = Process.Start(new ProcessStartInfo
                    {
                        FileName = cmdExe,
                        Arguments = "/v:on /c \"" + certCmd.ToString() + "\"",
                        Verb = "runas",
                        WindowStyle = ProcessWindowStyle.Hidden,
                        UseShellExecute = true
                    }))
                    {
                        if (p != null)
                        {
                            if (!p.WaitForExit(15000))
                            {
                                certWarn = "虚拟显示器测试证书清理超时，请手动检查系统证书存储。";
                            }
                            else if (p.ExitCode != 0)
                            {
                                certWarn = "虚拟显示器测试证书清理返回非零状态，请以管理员身份核对证书存储。";
                            }
                        }
                    }
                }
                catch
                {
                    certWarn = "未能清理虚拟显示器测试证书（可能已取消 UAC 授权）。";
                }
            }

            if (!silent)
            {
                string doneMsg = string.IsNullOrEmpty(certWarn)
                    ? "My Computer 已成功卸载。"
                    : "My Computer 已卸载，但证书清理提示：" + certWarn;
                MessageBox.Show(doneMsg, "卸载完成", MessageBoxButtons.OK,
                    string.IsNullOrEmpty(certWarn) ? MessageBoxIcon.Information : MessageBoxIcon.Warning);
            }

            // Defer directory self-removal until after cert cleanup and modal dialog finish,
            // so Uninstall.exe releases its handle before rmdir executes.
            if (!string.IsNullOrWhiteSpace(installDir) && Directory.Exists(installDir))
            {
                try
                {
                    string fullDir = Path.GetFullPath(installDir).TrimEnd('\\', '/');
                    string root = (Path.GetPathRoot(fullDir) ?? "").TrimEnd('\\', '/');
                    string[] forbiddenDirs = new[]
                    {
                        Environment.GetFolderPath(Environment.SpecialFolder.Windows),
                        Environment.GetFolderPath(Environment.SpecialFolder.System),
                        Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                        Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86),
                        Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                        Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                        Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
                        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Downloads"),
                    };
                    bool isForbiddenDir = false;
                    foreach (string fd in forbiddenDirs)
                    {
                        if (!string.IsNullOrWhiteSpace(fd))
                        {
                            string normFd = Path.GetFullPath(fd).TrimEnd('\\', '/');
                            if (string.Equals(fullDir, normFd, StringComparison.OrdinalIgnoreCase))
                            {
                                isForbiddenDir = true;
                                break;
                            }
                        }
                    }
                    bool isSafeTarget =
                        !string.IsNullOrEmpty(fullDir)
                        && Path.IsPathRooted(fullDir)
                        && !string.Equals(fullDir, root, StringComparison.OrdinalIgnoreCase)
                        && !isForbiddenDir
                        && fullDir.IndexOfAny(new[] { '"', '&', '|', '<', '>', '^', '%', '\r', '\n' }) < 0
                        && (File.Exists(Path.Combine(fullDir, "My Computer.exe"))
                            || File.Exists(Path.Combine(fullDir, "Uninstall.exe"))
                            || File.Exists(Path.Combine(fullDir, "desktop", "server.py")));
                    if (isSafeTarget)
                    {
                        string sysDirUninst = ResolveSystemDirectory();
                        Process.Start(new ProcessStartInfo
                        {
                            FileName = Path.Combine(sysDirUninst, "cmd.exe"),
                            Arguments = string.Format(
                                "/c for /l %i in (1,1,10) do (ping -n 2 127.0.0.1 >nul & rmdir /s /q \"{0}\" & if not exist \"{0}\" exit /b 0)",
                                fullDir),
                            CreateNoWindow = true,
                            UseShellExecute = false
                        });
                    }
                }
                catch { }
            }
            return (silent && (!string.IsNullOrEmpty(fwWarn) || !string.IsNullOrEmpty(certWarn))) ? 2 : 0;
        }

        private class InstallerForm : Form
        {
            private readonly TextBox _dirBox;
            private readonly CheckBox _chkDesktop;
            private readonly CheckBox _chkStartMenu;
            private readonly CheckBox _chkAutoStart;
            private readonly CheckBox _chkLaunch;
            private readonly ProgressBar _progress;
            private readonly Label _statusLabel;
            private readonly Button _btnInstall;
            private readonly Button _btnBrowse;
            private readonly Button _btnClose;
            private bool _installing;

            public InstallerForm(string initialDir)
            {
                Text = string.Format("{0} v{1} 安装向导", AppName, AppVersion);
                ClientSize = new Size(520, 410);
                FormBorderStyle = FormBorderStyle.FixedDialog;
                MaximizeBox = false;
                StartPosition = FormStartPosition.CenterScreen;
                BackColor = Color.FromArgb(250, 251, 253);
                Font = new Font("Microsoft YaHei UI", 9.5f);
                try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

                Panel header = new Panel
                {
                    Dock = DockStyle.Top,
                    Height = 86,
                    BackColor = Color.FromArgb(22, 25, 30)
                };
                Label title = new Label
                {
                    Text = string.Format("My Computer  v{0}", AppVersion),
                    ForeColor = Color.White,
                    Font = new Font("Microsoft YaHei UI", 16f, FontStyle.Bold),
                    Location = new Point(22, 16),
                    AutoSize = true
                };
                Label sub = new Label
                {
                    Text = "免 Python 环境 · 系统托盘常驻 · 开机自启 · 平板无线副屏与键鼠协同",
                    ForeColor = Color.FromArgb(186, 196, 210),
                    Font = new Font("Microsoft YaHei UI", 9f),
                    Location = new Point(24, 52),
                    AutoSize = true
                };
                header.Controls.Add(title);
                header.Controls.Add(sub);
                Controls.Add(header);

                Label lblDir = new Label
                {
                    Text = "安装目录（无需管理员权限）：",
                    Location = new Point(24, 106),
                    AutoSize = true
                };
                Controls.Add(lblDir);

                _dirBox = new TextBox
                {
                    Text = initialDir,
                    Location = new Point(24, 130),
                    Width = 382
                };
                Controls.Add(_dirBox);

                _btnBrowse = new Button
                {
                    Text = "浏览...",
                    Location = new Point(414, 128),
                    Width = 82,
                    Height = 27
                };
                _btnBrowse.Click += (s, e) =>
                {
                    using (FolderBrowserDialog dlg = new FolderBrowserDialog())
                    {
                        dlg.SelectedPath = _dirBox.Text;
                        if (dlg.ShowDialog(this) == DialogResult.OK)
                        {
                            _dirBox.Text = Path.Combine(dlg.SelectedPath, "MyComputer");
                        }
                    }
                };
                Controls.Add(_btnBrowse);

                _chkDesktop = new CheckBox
                {
                    Text = "创建桌面快捷方式",
                    Checked = true,
                    Location = new Point(26, 174),
                    AutoSize = true
                };
                _chkStartMenu = new CheckBox
                {
                    Text = "添加到开始菜单（含卸载入口）",
                    Checked = true,
                    Location = new Point(26, 202),
                    AutoSize = true
                };
                _chkAutoStart = new CheckBox
                {
                    Text = "开机自动启动（静默驻留右下角托盘）",
                    Checked = true,
                    Location = new Point(26, 230),
                    AutoSize = true
                };
                _chkLaunch = new CheckBox
                {
                    Text = "安装完成后立即启动 My Computer",
                    Checked = true,
                    Location = new Point(26, 258),
                    AutoSize = true
                };
                Controls.Add(_chkDesktop);
                Controls.Add(_chkStartMenu);
                Controls.Add(_chkAutoStart);
                Controls.Add(_chkLaunch);

                _statusLabel = new Label
                {
                    Text = "准备就绪，点击「立即安装」开始（全程离线，不联网）。",
                    ForeColor = Color.FromArgb(80, 90, 104),
                    Location = new Point(24, 298),
                    Width = 472,
                    Height = 22
                };
                Controls.Add(_statusLabel);

                _progress = new ProgressBar
                {
                    Location = new Point(24, 322),
                    Width = 472,
                    Height = 16,
                    Minimum = 0,
                    Maximum = 100
                };
                Controls.Add(_progress);

                _btnInstall = new Button
                {
                    Text = "立即安装",
                    Location = new Point(296, 356),
                    Width = 106,
                    Height = 34,
                    BackColor = Color.FromArgb(37, 99, 235),
                    ForeColor = Color.White,
                    FlatStyle = FlatStyle.Flat
                };
                _btnInstall.FlatAppearance.BorderSize = 0;
                _btnInstall.Click += OnInstallClick;
                Controls.Add(_btnInstall);

                _btnClose = new Button
                {
                    Text = "取消",
                    Location = new Point(412, 356),
                    Width = 84,
                    Height = 34
                };
                _btnClose.Click += (s, e) => Close();
                Controls.Add(_btnClose);
            }

            private void OnInstallClick(object sender, EventArgs e)
            {
                if (_installing) return;
                string dir = (_dirBox.Text ?? "").Trim();
                if (string.IsNullOrEmpty(dir))
                {
                    MessageBox.Show("请选择有效的安装目录。", AppName, MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
                _installing = true;
                _btnInstall.Enabled = false;
                _btnBrowse.Enabled = false;
                _dirBox.Enabled = false;
                _chkDesktop.Enabled = false;
                _chkStartMenu.Enabled = false;
                _chkAutoStart.Enabled = false;
                _chkLaunch.Enabled = false;

                bool desktop = _chkDesktop.Checked;
                bool startMenu = _chkStartMenu.Checked;
                bool autoStart = _chkAutoStart.Checked;
                bool launch = _chkLaunch.Checked;

                ThreadPool.QueueUserWorkItem(_ =>
                {
                    try
                    {
                        PerformInstall(dir, desktop, startMenu, autoStart, launch, (pct, msg) =>
                        {
                            try
                            {
                                BeginInvoke((Action)(() =>
                                {
                                    _progress.Value = Math.Max(0, Math.Min(100, pct));
                                    _statusLabel.Text = msg;
                                }));
                            }
                            catch { }
                        });
                        BeginInvoke((Action)(() =>
                        {
                            _installing = false;
                            _btnClose.Text = "完成";
                            MessageBox.Show(
                                string.Format("My Computer v{0} 已成功安装到：\n{1}", AppVersion, dir),
                                "安装完成",
                                MessageBoxButtons.OK,
                                MessageBoxIcon.Information
                            );
                            Close();
                        }));
                    }
                    catch (Exception ex)
                    {
                        BeginInvoke((Action)(() =>
                        {
                            _installing = false;
                            _btnInstall.Enabled = true;
                            _btnBrowse.Enabled = true;
                            _dirBox.Enabled = true;
                            _chkDesktop.Enabled = true;
                            _chkStartMenu.Enabled = true;
                            _chkAutoStart.Enabled = true;
                            _chkLaunch.Enabled = true;
                            _statusLabel.Text = "安装失败：" + ex.Message;
                            MessageBox.Show("安装过程中出错：\n" + ex.Message, "安装失败", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        }));
                    }
                });
            }
        }
    }
}
