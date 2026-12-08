// XiangHua.exe — 像话桌面壳启动桩（证书签名对象；真正的一次性编排逻辑在 app\shell.py）。
//
// 布局约定（与 build.ps1 对应，见 docs/DESKTOP_PACKAGING_EVALUATION.md §示例1）：
//   <root>\XiangHua.exe                     本桩
//   <root>\xianghua.conf                    可选覆盖：python= / script= / workdir= / home=
//   缺省（便携布局）：python=<root>\runtime\Scripts\pythonw.exe
//                     script=<root>\app\shell.py
//                     workdir = script 所在目录
//                     home    = 不设（XIANGHUA_HOME 数据目录分离依赖 A1 落地）
//
// 行为：读取配置 → 以 pythonw 隐藏拉起 shell.py（瘦壳：单实例互斥/bootstrap 引导页/
// 后端子进程生命周期都在其内处理）→ 本桩立即退出。窗口关闭时 shell.py 负责结束后端。
//
// 编译（build.ps1 调用）：
//   csc /nologo /target:winexe /out:XiangHua.exe launcher.cs
// 可选：/win32icon:icon.ico 加产品图标。

using System;
using System.Diagnostics;
using System.IO;

internal static class Program {
    private static int Main() {
        try {
            string root = AppDomain.CurrentDomain.BaseDirectory ?? ".";
            string python = Path.Combine(root, "runtime", "Scripts", "pythonw.exe");
            string script = Path.Combine(root, "app", "shell.py");
            string workdir = null;
            // 数据根默认：安装形态（conf 未写 home）→ %LOCALAPPDATA%\XiangHua；
            // 便携形态由 conf 显式 home=<stage>\data；dev conf 写空 home= 保持仓库布局。
            string home = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "XiangHua");
            bool homeSet = false;

            string conf = Path.Combine(root, "xianghua.conf");
            if (File.Exists(conf)) {
                foreach (string raw in File.ReadAllLines(conf)) {
                    string line = raw.Trim();
                    if (line.Length == 0 || line[0] == '#' || line[0] == ';') continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    string key = line.Substring(0, eq).Trim().ToLowerInvariant();
                    string val = Environment.ExpandEnvironmentVariables(line.Substring(eq + 1).Trim());
                    // 安装版 conf 用相对路径（相对 <root>）；便携/dev 的绝对路径不受影响
                    Func<string, string> resolve = v =>
                        (v.Length > 0 && !Path.IsPathRooted(v)) ? Path.GetFullPath(Path.Combine(root, v)) : v;
                    switch (key) {
                        case "python": python = resolve(val); break;
                        case "script": script = resolve(val); break;
                        case "workdir": workdir = resolve(val); break;
                        case "home":
                            home = resolve(val);
                            homeSet = true;   // 空值 = 显式清空 → 用脚本侧缺省（仓库布局）
                            break;
                    }
                }
            }

            if (!File.Exists(python) || !File.Exists(script)) {
                return 2; // 布局缺失：安装器保证布局，这里静默退出避免报错弹窗
            }

            var psi = new ProcessStartInfo {
                FileName = python,
                Arguments = "\"" + Path.GetFullPath(script) + "\"",
                WorkingDirectory = workdir ?? Path.GetDirectoryName(Path.GetFullPath(script)),
                UseShellExecute = false,
            };
            if (homeSet && home.Trim().Length > 0) {
                psi.EnvironmentVariables["XIANGHUA_HOME"] = home;
            }
            // A3（随包 ffmpeg 优先）：<root>\bin 在前，PATH 在后——后端 shutil.which
            // 会先命中随包 ffmpeg；用户机已装 ffmpeg 时其 PATH 仍在后面兜底。
            string bundledBin = Path.Combine(root, "bin");
            if (Directory.Exists(bundledBin)) {
                var path = new System.Text.StringBuilder(bundledBin);
                string existing = psi.EnvironmentVariables["PATH"];
                if (!string.IsNullOrEmpty(existing)) {
                    path.Append(';').Append(existing);
                }
                psi.EnvironmentVariables["PATH"] = path.ToString();
            }
            Process.Start(psi);
            return 0;
        } catch {
            return 1;
        }
    }
}
