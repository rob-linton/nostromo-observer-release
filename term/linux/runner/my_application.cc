#include "my_application.h"

#include <flutter_linux/flutter_linux.h>
#ifdef GDK_WINDOWING_X11
#include <gdk/gdkx.h>
#endif

#include <unistd.h>

#include "flutter/generated_plugin_registrant.h"

static constexpr char kWindowChannel[] = "org.example.observerReview.term/window";

static constexpr char kDefaultTitle[] = "nostromo-term";

struct _MyApplication {
  GtkApplication parent_instance;
  char** dart_entrypoint_arguments;

  GtkWindow* window;
  GtkHeaderBar* header_bar;
  FlMethodChannel* window_channel;

  gboolean has_target_position;
  int target_x;
  int target_y;
};

G_DEFINE_TYPE(MyApplication, my_application, GTK_TYPE_APPLICATION)

static gboolean monitor_is_builtin(GdkMonitor* monitor) {
  const gchar* model = gdk_monitor_get_model(monitor);
  if (model == nullptr) {
    return FALSE;
  }
  return g_str_has_prefix(model, "eDP") || g_str_has_prefix(model, "LVDS") ||
         g_str_has_prefix(model, "DSI");
}

static void size_window_for_external_monitor(MyApplication* self,
                                             GtkWindow* window) {
  GdkDisplay* display = gdk_display_get_default();
  if (display == nullptr) {
    return;
  }

  GdkMonitor* largest_external = nullptr;
  gint64 largest_area = 0;
  int n_monitors = gdk_display_get_n_monitors(display);
  for (int i = 0; i < n_monitors; i++) {
    GdkMonitor* monitor = gdk_display_get_monitor(display, i);
    if (monitor == nullptr || monitor_is_builtin(monitor)) {
      continue;
    }
    GdkRectangle geometry;
    gdk_monitor_get_geometry(monitor, &geometry);
    gint64 area = static_cast<gint64>(geometry.width) * geometry.height;
    if (area > largest_area) {
      largest_area = area;
      largest_external = monitor;
    }
  }

  if (largest_external == nullptr) {
    return;
  }

  GdkRectangle workarea;
  gdk_monitor_get_workarea(largest_external, &workarea);

  int width = workarea.width / 3;
  int height = workarea.height / 2;
  gtk_window_set_default_size(window, width, height);

  int offset = static_cast<int>(getpid() % 12) * 24;
  self->target_x = workarea.x + offset;
  self->target_y = workarea.y + offset;
  self->has_target_position = TRUE;
}

static gchar* bundle_data_path(const gchar* relative) {
  g_autofree gchar* executable = g_file_read_link("/proc/self/exe", nullptr);
  if (executable == nullptr) {
    return nullptr;
  }
  g_autofree gchar* dir = g_path_get_dirname(executable);
  return g_build_filename(dir, "data", relative, nullptr);
}

static FlMethodResponse* handle_set_title(MyApplication* self, FlValue* args) {
  if (args == nullptr || fl_value_get_type(args) != FL_VALUE_TYPE_STRING) {
    return FL_METHOD_RESPONSE(
        fl_method_error_response_new("bad_args", "expected String", nullptr));
  }
  const gchar* title = fl_value_get_string(args);
  if (self->window != nullptr) {
    gtk_window_set_title(self->window, title);
  }
  if (self->header_bar != nullptr) {
    gtk_header_bar_set_title(self->header_bar, title);
  }
  return FL_METHOD_RESPONSE(fl_method_success_response_new(nullptr));
}

static FlMethodResponse* handle_set_dock_icon(MyApplication* self,
                                              FlValue* args) {
  const gchar* variant = "worker";
  if (args != nullptr && fl_value_get_type(args) == FL_VALUE_TYPE_STRING) {
    variant = fl_value_get_string(args);
  }
  const gchar* filename = g_strcmp0(variant, "controller") == 0
                              ? "icons/controller.png"
                              : "icons/worker.png";

  g_autofree gchar* path = bundle_data_path(filename);
  if (path == nullptr || !g_file_test(path, G_FILE_TEST_EXISTS)) {
    g_warning("setDockIcon(%s): icon missing at %s", variant,
              path == nullptr ? "(unresolved)" : path);
    return FL_METHOD_RESPONSE(fl_method_error_response_new(
        "missing_asset", "icon not found in bundle", nullptr));
  }

  g_autoptr(GError) error = nullptr;
  gtk_window_set_default_icon_from_file(path, &error);
  if (error != nullptr) {
    return FL_METHOD_RESPONSE(fl_method_error_response_new(
        "icon_load_failed", error->message, nullptr));
  }
  if (self->window != nullptr &&
      !gtk_window_set_icon_from_file(self->window, path, &error)) {
    return FL_METHOD_RESPONSE(fl_method_error_response_new(
        "icon_load_failed", error == nullptr ? "unknown" : error->message,
        nullptr));
  }
  return FL_METHOD_RESPONSE(fl_method_success_response_new(nullptr));
}

static void window_method_call_cb(FlMethodChannel* channel,
                                  FlMethodCall* method_call,
                                  gpointer user_data) {
  MyApplication* self = MY_APPLICATION(user_data);
  const gchar* method = fl_method_call_get_name(method_call);
  FlValue* args = fl_method_call_get_args(method_call);

  g_autoptr(FlMethodResponse) response = nullptr;
  if (g_strcmp0(method, "setTitle") == 0) {
    response = handle_set_title(self, args);
  } else if (g_strcmp0(method, "setDockIcon") == 0) {
    response = handle_set_dock_icon(self, args);
  } else {
    response = FL_METHOD_RESPONSE(fl_method_not_implemented_response_new());
  }

  g_autoptr(GError) error = nullptr;
  if (!fl_method_call_respond(method_call, response, &error)) {
    g_warning("Failed to respond to %s: %s", method, error->message);
  }
}

static void first_frame_cb(MyApplication* self, FlView* view) {
  GtkWidget* toplevel = gtk_widget_get_toplevel(GTK_WIDGET(view));
  gtk_widget_show(toplevel);
  if (self->has_target_position) {
    gtk_window_move(GTK_WINDOW(toplevel), self->target_x, self->target_y);
  }
}

static void my_application_activate(GApplication* application) {
  MyApplication* self = MY_APPLICATION(application);
  GtkWindow* window =
      GTK_WINDOW(gtk_application_window_new(GTK_APPLICATION(application)));
  self->window = window;

  gboolean use_header_bar = TRUE;
#ifdef GDK_WINDOWING_X11
  GdkScreen* screen = gtk_window_get_screen(window);
  if (GDK_IS_X11_SCREEN(screen)) {
    const gchar* wm_name = gdk_x11_screen_get_window_manager_name(screen);
    if (g_strcmp0(wm_name, "GNOME Shell") != 0) {
      use_header_bar = FALSE;
    }
  }
#endif
  if (use_header_bar) {
    GtkHeaderBar* header_bar = GTK_HEADER_BAR(gtk_header_bar_new());
    gtk_widget_show(GTK_WIDGET(header_bar));
    gtk_header_bar_set_title(header_bar, kDefaultTitle);
    gtk_header_bar_set_show_close_button(header_bar, TRUE);
    gtk_window_set_titlebar(window, GTK_WIDGET(header_bar));
    self->header_bar = header_bar;
  }
  gtk_window_set_title(window, kDefaultTitle);

  gtk_window_set_default_size(window, 1280, 720);
  size_window_for_external_monitor(self, window);

  g_autoptr(FlDartProject) project = fl_dart_project_new();
  fl_dart_project_set_dart_entrypoint_arguments(
      project, self->dart_entrypoint_arguments);

  FlView* view = fl_view_new(project);
  GdkRGBA background_color;
  gdk_rgba_parse(&background_color, "#000000");
  fl_view_set_background_color(view, &background_color);
  gtk_widget_show(GTK_WIDGET(view));
  gtk_container_add(GTK_CONTAINER(window), GTK_WIDGET(view));

  g_signal_connect_swapped(view, "first-frame", G_CALLBACK(first_frame_cb),
                           self);
  gtk_widget_realize(GTK_WIDGET(view));

  fl_register_plugins(FL_PLUGIN_REGISTRY(view));

  g_autoptr(FlStandardMethodCodec) codec = fl_standard_method_codec_new();
  self->window_channel = fl_method_channel_new(
      fl_engine_get_binary_messenger(fl_view_get_engine(view)), kWindowChannel,
      FL_METHOD_CODEC(codec));
  fl_method_channel_set_method_call_handler(self->window_channel,
                                            window_method_call_cb, self,
                                            nullptr);

  gtk_widget_grab_focus(GTK_WIDGET(view));
}

static gboolean my_application_local_command_line(GApplication* application,
                                                  gchar*** arguments,
                                                  int* exit_status) {
  MyApplication* self = MY_APPLICATION(application);
  self->dart_entrypoint_arguments = g_strdupv(*arguments + 1);

  g_autoptr(GError) error = nullptr;
  if (!g_application_register(application, nullptr, &error)) {
    g_warning("Failed to register: %s", error->message);
    *exit_status = 1;
    return TRUE;
  }

  g_application_activate(application);
  *exit_status = 0;

  return TRUE;
}

static void my_application_startup(GApplication* application) {


  G_APPLICATION_CLASS(my_application_parent_class)->startup(application);
}

static void my_application_shutdown(GApplication* application) {


  G_APPLICATION_CLASS(my_application_parent_class)->shutdown(application);
}

static void my_application_dispose(GObject* object) {
  MyApplication* self = MY_APPLICATION(object);
  g_clear_pointer(&self->dart_entrypoint_arguments, g_strfreev);
  g_clear_object(&self->window_channel);
  G_OBJECT_CLASS(my_application_parent_class)->dispose(object);
}

static void my_application_class_init(MyApplicationClass* klass) {
  G_APPLICATION_CLASS(klass)->activate = my_application_activate;
  G_APPLICATION_CLASS(klass)->local_command_line =
      my_application_local_command_line;
  G_APPLICATION_CLASS(klass)->startup = my_application_startup;
  G_APPLICATION_CLASS(klass)->shutdown = my_application_shutdown;
  G_OBJECT_CLASS(klass)->dispose = my_application_dispose;
}

static void my_application_init(MyApplication* self) {
  self->window = nullptr;
  self->header_bar = nullptr;
  self->window_channel = nullptr;
  self->has_target_position = FALSE;
  self->target_x = 0;
  self->target_y = 0;
}

MyApplication* my_application_new() {
  g_set_prgname(APPLICATION_ID);

  return MY_APPLICATION(g_object_new(my_application_get_type(),
                                     "application-id", APPLICATION_ID, "flags",
                                     G_APPLICATION_NON_UNIQUE, nullptr));
}
