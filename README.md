# Agent Harness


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

### text chat

### image understanding

### tool call


## Package and release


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




