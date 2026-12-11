
<div align="center">

  <!-- Logo 图片。你需要准备一张图片，放到你的项目里，然后修改 src 路径 -->
  <img src="docs/images/logo.png" alt="Agent Harness Logo" width="120" />

  <!-- 项目大标题 -->
  <h1>Agent Harness</h1>

  
</div>


## Install

### windows



## Quick start

After setting up the environment for the corresponding system platform, you can use the following guide to quickly get started.

### windows

On a Windows system, open two command line windows using PowerShell or similar, to support running the engine-side and user-side processes, so that it can be used.

engine side

    conda activate Agent
    cd .\Agent_Harness\
    .\run_engine.ps1

Use side

    conda activate Agent
    cd .\Agent_Harness\
    .\run_windows_app.ps1

After successfully registering and logging in, the following screen will appear.

<img src="docs/images/quick_start_one.png" alt="登录成功后的主界面" width="700">

Now you can start using it for real.

## Basic use

### connect

Open the menu in the top left corner of the interface, click on Connection Settings, and the following window will pop up. Then just enter the corresponding sk-key to connect.

<img src="docs/images/basic_use_connect_one.png" alt="准备输入sk-key进行连接的窗口界面" width="700">


After that, you can chat with text, images, and more in the box below.

### tool call

Currently, the entire Agent Harness still supports calling a variety of tools, such as all kinds of command-line operations on the user side, connecting to and using the company's DingTalk MCP tools, and so on.

## Package and release

Currently, the project can mainly be packaged and released on the Windows system platform.

### windows of windows

Software that can be packaged and released for use on Windows

    conda activate Agent
    cd .\Agent_Harness\
    .\package_windows.ps1

Once the build is finished, you can find a main.exe executable file under the HarnessAPP folder in your local dist directory. Just click it, and you can start running and using the official release version.

### windows of android

Software for packaging and releasing Android apps on Windows

    conda activate Agent
    cd .\Agent_Harness\
    .\run_android_app.ps1

Once it runs successfully, you can find an .apk installation file at the path buildandroid-arm64android-buildbuildoutputsapkdebug on your local machine, which you can upload to your Android phone to install and use.

## Common questions and answers




