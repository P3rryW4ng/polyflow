The Android home Activity builds a button for each HomePage.tabs() title and passes
button clicks to HomePage.open(String), whose rows populate a ListView.
HomePage(List<String> savedTitles) receives the current user's saved titles.
FavoritesList.rows(List<String> savedTitles) supplies display rows for the saved list.
