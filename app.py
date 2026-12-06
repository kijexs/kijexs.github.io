from flask import Flask, render_template

app = Flask(__name__)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/magic")
def magic():
    return render_template("magic.html")


if __name__ == "__main__":
    app.run(debug=True)