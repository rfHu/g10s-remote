@echo off
REM 本文件必须保存为 GBK（cp936）：cmd 在 936 代码页下逐字节读批处理，
REM 文件里一旦混入改动代码页的命令，后面的行会从错误的偏移开始解析。
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Release G10S-Remote

set "DRY="
if /i "%~1"=="--dry-run" set "DRY=1"

echo ============================================
echo   Release G10S-Remote
echo ============================================
echo.
echo 这个脚本做的事，就是整套发版流程：
echo   1. 检查 VERSION 是正式号、工作区已提交、tag 没被占用
echo   2. 结束还开着的旧进程 - 打包 - 核对产物与 release notes
echo   3. 打 tag，把 main 与 tag 推到 GitHub 和 Gitea
echo   4. gh 建 Release 并上传 exe，最后打印远端状态
echo.
if defined DRY (
  echo 【dry-run】只做到打 tag 之前，不会推任何东西。
) else (
  echo 发版前请确认：CHANGELOG 已写、说明页已重新生成、测试套件全过。
)
echo.
pause

REM ---------- 1. 版本号 ----------
set /p VER=<VERSION
if not defined VER (
  echo [ERROR] VERSION 文件是空的。
  goto :fail
)
echo %VER% | findstr /i "\-pre" >nul
if not errorlevel 1 (
  echo [ERROR] VERSION 还是预发布号 %VER% - 预发布只本地打包，不发 Release。
  echo         先把它改成正式号，例如 1.0.0，再跑这个脚本。
  goto :fail
)
echo 版本: v%VER%
echo.

REM ---------- 2. 工作区必须干净 ----------
set "DIRTY="
for /f "delims=" %%i in ('git status --porcelain') do set "DIRTY=1"
if defined DIRTY (
  echo [ERROR] 工作区有未提交的改动。Release 必须对应一个已提交的版本：
  echo.
  git status --short
  echo.
  echo         先提交，再重新运行本脚本。
  goto :fail
)
echo 工作区干净: 已提交。

REM ---------- 3. 日期与 tag ----------
set "DATE="
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "Get-Date -Format yyyyMMdd"`) do set "DATE=%%i"
if not defined DATE set "DATE=%date:~0,4%%date:~5,2%%date:~8,2%"
set "TAG=v%VER%-%DATE%"
git rev-parse -q --verify "refs/tags/%TAG%" >nul 2>nul
if not errorlevel 1 (
  echo [ERROR] tag %TAG% 已经存在，说明这个版本发过了。
  echo         确认 VERSION 是否该往上加。
  goto :fail
)
echo tag: %TAG%

REM ---------- 4. 结束残留进程 ----------
echo.
echo 结束还开着的 G10S-Remote 进程...
set "ALIVE="
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "Get-Process G10S-Remote* -ErrorAction SilentlyContinue ^| ForEach-Object { $_.Id }"`) do (
  echo   结束 PID %%p
  taskkill /F /PID %%p >nul 2>nul
  set "ALIVE=1"
)
if defined ALIVE (
  powershell -NoProfile -Command "if (Get-Process G10S-Remote* -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
  if errorlevel 1 (
    echo [ERROR] 还有进程没结束，打包会撞单实例保护。
    goto :fail
  )
  echo 已全部结束。
) else (
  echo 没有在跑的进程。
)

REM ---------- 5. 打包 ----------
echo.
echo 打包中 - 大约十几秒...
call build.bat <nul
if errorlevel 1 (
  echo [ERROR] build.bat 失败。
  goto :fail
)
if not exist "dist\G10S-Remote-v%VER%.exe" (
  echo [ERROR] 找不到 dist\G10S-Remote-v%VER%.exe。
  goto :fail
)
for %%A in ("dist\G10S-Remote-v%VER%.exe") do set "PKGSIZE=%%~zA"
if !PKGSIZE! LSS 5000000 (
  echo [ERROR] 产物只有 !PKGSIZE! 字节，明显不对。
  goto :fail
)
echo 产物: dist\G10S-Remote-v%VER%.exe  ^(!PKGSIZE! 字节^)

REM ---------- 6. release notes ----------
if not exist "dist\release-notes-v%VER%.md" (
  echo [ERROR] 缺少 dist\release-notes-v%VER%.md。
  echo         Release 正文就是这份文件，先写好再发。
  goto :fail
)
echo 正文: dist\release-notes-v%VER%.md

if defined DRY (
  echo.
  echo ============================================
  echo   dry-run 结束：一切就绪，但 tag 与 Release 都没动。
  echo ============================================
  pause
  exit /b 0
)

REM ---------- 7. 打 tag ----------
echo.
git tag "%TAG%"
if errorlevel 1 (
  echo [ERROR] 打 tag 失败。
  goto :fail
)
echo 已打 tag: %TAG%

REM ---------- 8. 推 main 与 tag ----------
echo.
echo 推送 main 与 tag - origin 的两个 push url 就是 GitHub 与 Gitea...
git -c protocol.version=0 push origin main
if errorlevel 1 (
  echo [ERROR] 推 main 失败。tag 已打在本机，修好网络后手动重推即可。
  goto :fail
)
git -c protocol.version=0 push origin "%TAG%"
if errorlevel 1 (
  echo [ERROR] 推 tag 失败。
  goto :fail
)
echo 推送完成。

REM ---------- 9. 建 Release ----------
echo.
where gh >nul 2>nul
if errorlevel 1 (
  set "GH=C:\Program Files\GitHub CLI\gh.exe"
) else (
  set "GH=gh"
)
echo 建 Release - 上传 exe 可能要一会儿...
"%GH%" release create "%TAG%" "dist\G10S-Remote-v%VER%.exe" --title "G10S Pro 遥控器桥接 v%VER%" --notes-file "dist\release-notes-v%VER%.md"
if errorlevel 1 (
  echo [ERROR] gh release create 失败。
  goto :fail
)

REM ---------- 10. 核实远端状态 ----------
echo.
echo 远端状态:
"%GH%" release view "%TAG%" --json tagName,url,assets --jq ".tagName, .url, (.assets[] | .name + \"  \" + .state)"
echo.
echo 以上附件状态应为 uploaded，才算真的发出去了。

REM ---------- 11. 起新包 ----------
echo.
echo 启动新版本...
start "" "dist\G10S-Remote-v%VER%.exe"
echo 已启动，请确认托盘图标出现、版本号正确。
echo.
echo ============================================
echo   发布完成: %TAG%
echo ============================================
pause
exit /b 0

:fail
echo.
echo ============================================
echo   已中止。发布没有完成，请按上面那行处理。
echo.
echo   若停在「打 tag」之后的步骤，tag 已经在本机了：
echo     git tag -d %TAG%            撤掉本地 tag 后重跑
echo     gh release create ...       只补发 Release
echo ============================================
pause
exit /b 1
