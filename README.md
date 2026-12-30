
<div align="center">

  <!-- Logo 图片。你需要准备一张图片，放到你的项目里，然后修改 src 路径 -->
  <img src="docs/images/logo.png" alt="Agent Harness Logo" width="240" />

  <!-- 项目大标题 -->
  <h1>Agent Harness</h1>

  <!-- 一句话标语（Slogan） -->
  <p>🚀 面向真人与 AI Agent 的 自动化运行框架 —— 纯终端向导 · 工具调用 · 多端分发 · 双角色工作流。</p>
  
  <!-- 徽章（Badges），点击徽章还可以跳转链接 -->
  <p>
    <img src="https://img.shields.io/badge/Python-3.13-blue" alt="Python Version" />
  </p>

  <!-- 导航链接 -->
  <p>
    <a href="#install">安装</a> · 
    <a href="#quick-start">快速上手</a> · 
    <a href="#basic-use">基本使用</a> · 
    <a href="#package-and-release">打包发布</a> · 
    <a href="#common-questions-and-answers">常见问题</a> · 
    中文 | <a href="#english">English</a>
  </p>

</div>


## Install

### windows

First, you need to go to the official Qt6 website to download the Qt6 installer for Windows and install it.

<img src="docs/images/install_windows_one.png" alt="windows上安装Qt6" width="700">

After that, you can create a separate conda environment to handle the installation of the related Python dependencies.

    conda create -n Agent python=3.13
    conda activate Agent
    python -m pip install -r ./requirements.txt

After that, just check whether the C++ and CMake build environment is properly set up. You can go to the CMake official website and download an installer like cmake-x.x.x-windows-x86_64.msi to install it. During installation, check the options 'Add CMake to the system PATH for all users' and 'Create CMake Desktop Icon'. After that, you can use the following commands to check if the environment is set up correctly.

    cmake --version

## Quick start

After setting up the environment for the corresponding system platform, you can use the following guide to quickly get started.

### windows

On a Windows system, open two command line windows using PowerShell or similar, to support running the engine-side and user-side processes, so that it can be used. Before running, you need to check whether the USE_SMALLEST_DATASETS flag in config.py under the Agent directory of Agent_Harness is set to True. If it's True, you can just use the smallest_datasets in the project to quickly get started.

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


## License

本项目 **Time-Intelligence / Agent Harness** 基于 **Apache License 2.0** 开源。

Copyright 2026 nextLB.

完整许可条款请参见 [LICENSE.txt](LICENSE.txt)。

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)

