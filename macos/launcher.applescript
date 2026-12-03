on run
	set launcherTitle to "Polyflow"
	activate
	try
		set choice to button returned of (display dialog "在 Codex 中打开 Polyflow 工作台。你可以先试用示例，也可以选择本机的项目文件夹。" with title launcherTitle buttons {"取消", "试用示例", "选择我的项目"} default button "试用示例" cancel button "取消")
		if choice is "选择我的项目" then
			set projectFolder to choose folder with prompt "选择要在 Polyflow 中使用的项目文件夹"
			set launcherArgs to "project " & quoted form of (POSIX path of projectFolder)
		else
			set launcherArgs to "demo"
		end if
	on error detail number errNumber
		if errNumber is not -128 then my showProblem("无法选择项目", detail)
		return
	end try

	try
		set launcherPath to POSIX path of (path to resource "launch-polyflow")
		set resultText to do shell script (quoted form of launcherPath & " " & launcherArgs)
		if resultText is "" then error "启动程序没有返回工作台文件夹的位置。"
		set consolePath to last paragraph of resultText
		if consolePath does not start with "/" then error "启动程序没有返回有效的工作台文件夹位置。"
	on error detail
		my showProblem("无法准备 Polyflow 工作台", detail)
		return
	end try

	try
		do shell script ("/usr/bin/open -b com.openai.codex " & quoted form of consolePath)
	on error
		my showProblem("工作台已准备好，但无法打开 Codex", "请确认已安装 Codex，然后在 Codex 中打开这个文件夹。" & return & return & consolePath)
	end try
end run

on showProblem(problemTitle, detail)
	display alert problemTitle message detail as warning buttons {"好"} default button "好"
end showProblem
