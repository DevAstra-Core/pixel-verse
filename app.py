# app.py
from flask import Flask
from flask_cors import CORS
from routes.library import library_bp
from routes.movies import movies_bp
from routes.ai import ai_bp
from routes.recommendations import recommendations_bp

app = Flask(__name__)
CORS(app, origins=["https://devastra-core.github.io"])

app.register_blueprint(library_bp, url_prefix="/api/library")
app.register_blueprint(movies_bp, url_prefix="/api/movies")
app.register_blueprint(ai_bp, url_prefix="/api/ai")
app.register_blueprint(recommendations_bp, url_prefix="/api/recommendations")

if __name__ == "__main__":
    app.run(debug=True, port=5000, threaded=True)