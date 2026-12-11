`GET /projects` got slow as customers added data: the database log shows hundreds of small queries for one page. The code behind it is `list_projects` in `app/listing.py`. Please fix it.

The frontend depends on the response, so it must stay exactly the same. `python seed.py` creates `app.db` with sample data. Python with SQLAlchemy and pytest is installed.
