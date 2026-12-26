欢迎使用 AndroidSim 共享文件夹！

- 本目录 (shared/) 与安卓模拟器内的 /sdcard/AndroidSimShared 目录双向同步。
- 放入此目录的文件（图片、文档、APK 等）会自动同步到模拟器中，可通过安卓“文件(Files)”应用查看。
- 在模拟器中保存到 /sdcard/AndroidSimShared 的文件也会自动同步到本目录。
- 出于沙箱安全隔离考虑，默认拦截 .exe/.bat/.ps1/.dll 等 Windows 可执行脚本文件向宿主机同步。
