---
name: windows-installer
description: Troubleshoot the Windows PowerShell installer when Flash cannot download or install.
---
On dev, a failed setup step prints its reason and stops the installer without exiting the PowerShell session that launched it. If a log path is shown, read the end of that file before retrying.

If Git is missing, install Git for Windows and open a new PowerShell session. Check `git --version` there. If cloning failed instead, check connectivity to GitHub and the error in the log. The public install command fetches the main branch, so its behavior can differ until the next release.
