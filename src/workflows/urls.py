from django.urls import path

from workflows import views

app_name = "workflows"

urlpatterns = [path("password/issue", views.issue, name="issue")]
