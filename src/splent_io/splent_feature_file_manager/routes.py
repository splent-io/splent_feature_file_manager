from flask import render_template
from splent_io.splent_feature_file_manager import file_manager_bp


@file_manager_bp.route("/file_manager", methods=["GET"])
def index():
    return render_template("file_manager/index.html")
