# Required screenshots before submission

The attached pytest_results.txt is the genuine output of a full test run (36 passed: 30 original + 6 additional).

Capture these two screenshots on your machine before the final ZIP is submitted:

1. Start the API with `python -m uvicorn aiapi.main:app --reload`, visit http://127.0.0.1:8000/docs, and save a screenshot showing the Swagger UI endpoint list as swagger_ui.png.
2. In a terminal, run `python -m pytest -o addopts="" -v`. When all tests pass, capture the terminal showing the results and save it as pytest_results.png.

The execution environment used to prepare this project could not render a browser screenshot. The screenshots must be captured locally; no fabricated screenshots are included.
