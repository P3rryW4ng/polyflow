The Android home Activity builds a button for each HomePage.tabs() title and passes
button clicks to HomePage.open(String), whose rows populate a ListView.
HomePage(List<String> savedTitles) receives the current user's saved titles.
FavoritesList.rows(List<String> savedTitles) supplies display rows for the saved list.

首页导航从 HomePage.tabs() 取出按钮标题。点击后，界面用 HomePage.open(String) 的返回行填充内容列表。初次打开首页显示「首页内容」。HomePage 构造参数中的收藏标题属于当前用户。
