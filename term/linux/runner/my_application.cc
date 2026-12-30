#include "my_application.h"

#include <flutter_linux/flutter_linux.h>
#ifdef GDK_WINDOWING_X11
#include <gdk/gdkx.h>
#endif

#include <unistd.h>

#include "flutter/generated_plugin_registrant.h"

// Platform channel shared with the macOS runner
// (term/macos/Runner/MainFlutterWindow.swift). Dart calls `setTitle` and
// `setDockIcon` on it — see `_windowChannel` in term/lib/main.dart. Both
// runners must implement the same method names, or the Dart side throws
// MissingPluginException on one platform.
static constexpr char kWindowChannel[] = "org.example.observerReview.term/window";

// Window title before Dart sets a real one. Matches BINARY_NAME.
static constexpr char kDefaultTitle[] = "nostromo-term";

struct _MyApplication {
  GtkApplication parent_instance;
  char** dart_entrypoint_arguments;

  // Owned by GTK; valid from activate() until the window is destroyed.
  GtkWindow* window;
  // Non-null only when running under GNOME Shell (see activate()).
  GtkHeaderBar* header_bar;
  // Kept alive for the process lifetime so Dart->native calls keep arriving.
  FlMethodChannel* window_channel;

  // Target position computed in activate(), applied once the window is shown.
  // Some window managers ignore gtk_window_move() on an unmapped window, so
  // the move is deferred to the first-frame callback.
  gboolean has_target_position;
  int target_x;
  int target_y;

  // B5: position captured when the window is hidden (setVisible false), so a
  // later show restores it to the SAME spot — GTK/X11 otherwise lets the WM
  // re-place the window on unmap→map.
  gboolean has_saved_pos;
  int saved_x;
  int saved_y;
};

G_DEFINE_TYPE(MyApplication, my_application, GTK_TYPE_APPLICATION)

// Whether a monitor is the machine's integrated panel, i.e. the Linux
// equivalent of macOS's CGDisplayIsBuiltin. GDK exposes the connector name
// ("eDP-1", "HDMI-1", "DP-2"); integrated laptop panels are always on an eDP /
// LVDS / DSI connector. Best-effort: some drivers report an EDID model string
// instead of a connector name, in which case the monitor is treated as
// external and the sizing below still applies.
static gboolean monitor_is_builtin(GdkMonitor* monitor) {
  const gchar* model = gdk_monitor_get_model(monitor);
  if (model == nullptr) {
    return FALSE;
  }
  return g_str_has_prefix(model, "eDP") || g_str_has_prefix(model, "LVDS") ||
         g_str_has_prefix(model, "DSI");
}

// Size + place the window relative to the largest EXTERNAL monitor (if one is
// connected):
//   width  = 1/3 of that monitor's usable width
//   height = 1/2 of that monitor's usable height
// anchored at its top-left, then PID-cascaded so stacked windows stay visually
// distinct. With NO external monitor, keep the default size (single-panel
// sessions get the stock geometry). This mirrors awakeFromNib() in
// term/macos/Runner/MainFlutterWindow.swift — keep the two in sync.
//
// Unlike macOS, GDK's coordinate space is top-origin, so the cascade offsets
// both x and y positively and the anchor is the workarea origin directly.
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

  // No external monitor: keep the default (template) geometry.
  if (largest_external == nullptr) {
    return;
  }

  // Workarea excludes panels / docks, matching NSScreen.visibleFrame.
  GdkRectangle workarea;
  gdk_monitor_get_workarea(largest_external, &workarea);

  int width = workarea.width / 3;
  int height = workarea.height / 2;
  gtk_window_set_default_size(window, width, height);

  // PID-based cascade: each new process offsets its window by N x 24 px
  // (down + right) so multiple windows don't sit at identical coords.
  int offset = static_cast<int>(getpid() % 12) * 24;
  self->target_x = workarea.x + offset;
  self->target_y = workarea.y + offset;
  self->has_target_position = TRUE;
}

// Resolves a path inside the installed bundle's data directory. The Linux
// bundle layout is <bundle>/nostromo-term + <bundle>/data/..., so the data dir
// is always a sibling of the executable.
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
  // Under GNOME the visible title lives on the header bar, not the window.
  if (self->header_bar != nullptr) {
    gtk_header_bar_set_title(self->header_bar, title);
  }
  return FL_METHOD_RESPONSE(fl_method_success_response_new(nullptr));
}

// Argument: "controller" | "worker" | nil.
//
// Linux has no per-window dock icon to swap the way macOS does, so the closest
// equivalent is the window/taskbar icon: it is what a Linux desktop shows in
// the switcher and dock, giving the same "which window is the controller"
// affordance. Sets both the process-wide default and this window's icon.
//
// IMPORTANT: runner/icons/*.png are 256x256, NOT the 1024x1024 masters used by
// the macOS xcassets. X11 stores the icon as _NET_WM_ICON, an uncompressed
// CARDINAL array of ARGB pixels, so a 1024x1024 image is a ~4 MB property —
// large enough that the request is dropped and the window silently ends up
// with NO icon at all (observed: `xprop _NET_WM_ICON` reported "not found"
// with the 1024px files, and the icon appeared as soon as they were scaled to
// 256px). If these are ever regenerated, keep them at 256x256 or smaller.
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

// ---- Window-layout geometry (org.example.observerReview.term/window) --------------------
//
// GDK is already TOP-LEFT origin (the wire format the broker's layout store
// uses), so — unlike the macOS runner — no coordinate flip is needed here.
// Monitor geometry origins are top-left global directly.

// A stable-ish fingerprint of one monitor, as a Dart map. `id` is
// "manufacturer:model" (the Linux analogue of the macOS CGDisplay UUID); name +
// dimensions are the fallback match when a replug changes the id.
static FlValue* monitor_fingerprint(GdkMonitor* monitor) {
  FlValue* m = fl_value_new_map();
  const gchar* manuf = gdk_monitor_get_manufacturer(monitor);
  const gchar* model = gdk_monitor_get_model(monitor);
  gchar* id = g_strdup_printf("%s:%s", manuf ? manuf : "", model ? model : "");
  fl_value_set_string_take(m, "id", fl_value_new_string(id));
  g_free(id);
  fl_value_set_string_take(m, "name",
                           fl_value_new_string(model ? model : "display"));
  GdkRectangle geo;
  gdk_monitor_get_geometry(monitor, &geo);
  fl_value_set_string_take(m, "width", fl_value_new_int(geo.width));
  fl_value_set_string_take(m, "height", fl_value_new_int(geo.height));
  fl_value_set_string_take(m, "originX", fl_value_new_int(geo.x));
  fl_value_set_string_take(m, "originY", fl_value_new_int(geo.y));
  return m;
}

static int fl_map_int(FlValue* map, const char* key) {
  FlValue* v = fl_value_lookup_string(map, key);
  if (v != nullptr && fl_value_get_type(v) == FL_VALUE_TYPE_INT) {
    return static_cast<int>(fl_value_get_int(v));
  }
  return 0;
}

static const char* fl_map_str(FlValue* map, const char* key) {
  FlValue* v = fl_value_lookup_string(map, key);
  if (v != nullptr && fl_value_get_type(v) == FL_VALUE_TYPE_STRING) {
    return fl_value_get_string(v);
  }
  return "";
}

static gboolean rect_on_any_monitor(GdkDisplay* display, int x, int y, int w,
                                    int h) {
  int n = gdk_display_get_n_monitors(display);
  for (int i = 0; i < n; i++) {
    GdkMonitor* m = gdk_display_get_monitor(display, i);
    if (m == nullptr) {
      continue;
    }
    GdkRectangle g;
    gdk_monitor_get_geometry(m, &g);
    if (x < g.x + g.width && x + w > g.x && y < g.y + g.height &&
        y + h > g.y) {
      return TRUE;
    }
  }
  return FALSE;
}

static FlMethodResponse* handle_get_geometry(MyApplication* self) {
  GdkDisplay* display = gdk_display_get_default();
  if (self->window == nullptr || display == nullptr) {
    return FL_METHOD_RESPONSE(fl_method_error_response_new(
        "no_window", "window not ready", nullptr));
  }
  int x = 0, y = 0, w = 0, h = 0;
  gtk_window_get_position(self->window, &x, &y);
  gtk_window_get_size(self->window, &w, &h);

  // g_autoptr: fl_method_success_response_new() takes its own ref on the value,
  // so our creating ref must be dropped when this function returns.
  g_autoptr(FlValue) map = fl_value_new_map();
  fl_value_set_string_take(map, "w", fl_value_new_int(w));
  fl_value_set_string_take(map, "h", fl_value_new_int(h));
  fl_value_set_string_take(map, "absX", fl_value_new_int(x));
  fl_value_set_string_take(map, "absY", fl_value_new_int(y));

  // The monitor the window is (mostly) on.
  GdkWindow* gdk_window = gtk_widget_get_window(GTK_WIDGET(self->window));
  GdkMonitor* monitor =
      gdk_window != nullptr
          ? gdk_display_get_monitor_at_window(display, gdk_window)
          : nullptr;
  if (monitor == nullptr) {
    monitor = gdk_display_get_primary_monitor(display);
  }
  if (monitor == nullptr && gdk_display_get_n_monitors(display) > 0) {
    monitor = gdk_display_get_monitor(display, 0);
  }
  if (monitor != nullptr) {
    GdkRectangle geo;
    gdk_monitor_get_geometry(monitor, &geo);
    fl_value_set_string_take(map, "display", monitor_fingerprint(monitor));
    fl_value_set_string_take(map, "xRel", fl_value_new_int(x - geo.x));
    fl_value_set_string_take(map, "yRel", fl_value_new_int(y - geo.y));
  } else {
    FlValue* empty = fl_value_new_map();
    fl_value_set_string_take(empty, "id", fl_value_new_string(""));
    fl_value_set_string_take(empty, "name", fl_value_new_string("display"));
    fl_value_set_string_take(empty, "width", fl_value_new_int(0));
    fl_value_set_string_take(empty, "height", fl_value_new_int(0));
    fl_value_set_string_take(empty, "originX", fl_value_new_int(0));
    fl_value_set_string_take(empty, "originY", fl_value_new_int(0));
    fl_value_set_string_take(map, "display", empty);
    fl_value_set_string_take(map, "xRel", fl_value_new_int(x));
    fl_value_set_string_take(map, "yRel", fl_value_new_int(y));
  }

  // All connected displays, for the store to validate later.
  FlValue* displays = fl_value_new_list();
  int n = gdk_display_get_n_monitors(display);
  for (int i = 0; i < n; i++) {
    GdkMonitor* m = gdk_display_get_monitor(display, i);
    if (m != nullptr) {
      fl_value_append_take(displays, monitor_fingerprint(m));
    }
  }
  fl_value_set_string_take(map, "displays", displays);

  return FL_METHOD_RESPONSE(fl_method_success_response_new(map));
}

static FlMethodResponse* handle_apply_geometry(MyApplication* self,
                                               FlValue* args) {
  if (args == nullptr || fl_value_get_type(args) != FL_VALUE_TYPE_MAP) {
    return FL_METHOD_RESPONSE(
        fl_method_error_response_new("bad_args", "expected map", nullptr));
  }
  GdkDisplay* display = gdk_display_get_default();
  if (self->window == nullptr || display == nullptr) {
    return FL_METHOD_RESPONSE(fl_method_error_response_new(
        "no_window", "window not ready", nullptr));
  }

  int x_rel = fl_map_int(args, "xRel");
  int y_rel = fl_map_int(args, "yRel");
  int w = fl_map_int(args, "w");
  int h = fl_map_int(args, "h");
  int abs_x = fl_map_int(args, "absX");
  int abs_y = fl_map_int(args, "absY");
  const char* d_id = fl_map_str(args, "displayId");
  const char* d_name = fl_map_str(args, "displayName");
  int d_w = fl_map_int(args, "displayWidth");
  int d_h = fl_map_int(args, "displayHeight");

  // Resolve the target monitor: by stable id first, then by name+dimensions.
  GdkMonitor* chosen = nullptr;
  int n = gdk_display_get_n_monitors(display);
  if (d_id != nullptr && d_id[0] != '\0') {
    for (int i = 0; i < n && chosen == nullptr; i++) {
      GdkMonitor* m = gdk_display_get_monitor(display, i);
      if (m == nullptr) {
        continue;
      }
      const gchar* manuf = gdk_monitor_get_manufacturer(m);
      const gchar* model = gdk_monitor_get_model(m);
      gchar* id = g_strdup_printf("%s:%s", manuf ? manuf : "",
                                  model ? model : "");
      if (g_strcmp0(id, d_id) == 0) {
        chosen = m;
      }
      g_free(id);
    }
  }
  if (chosen == nullptr && d_name != nullptr && d_name[0] != '\0') {
    for (int i = 0; i < n && chosen == nullptr; i++) {
      GdkMonitor* m = gdk_display_get_monitor(display, i);
      if (m == nullptr) {
        continue;
      }
      const gchar* model = gdk_monitor_get_model(m);
      GdkRectangle geo;
      gdk_monitor_get_geometry(m, &geo);
      if (g_strcmp0(model ? model : "display", d_name) == 0 &&
          geo.width == d_w && geo.height == d_h) {
        chosen = m;
      }
    }
  }

  int target_x, target_y;
  if (chosen != nullptr) {
    GdkRectangle geo;
    gdk_monitor_get_geometry(chosen, &geo);
    target_x = geo.x + x_rel;
    target_y = geo.y + y_rel;
  } else {
    // Display absent → fall back to the absolute frame from capture time.
    target_x = abs_x;
    target_y = abs_y;
  }

  // Keep the window visible: if it lands entirely off every monitor, re-anchor
  // it to the primary monitor's usable-area top-left with the saved size.
  if (!rect_on_any_monitor(display, target_x, target_y, w, h)) {
    GdkMonitor* primary = gdk_display_get_primary_monitor(display);
    if (primary == nullptr && n > 0) {
      primary = gdk_display_get_monitor(display, 0);
    }
    if (primary != nullptr) {
      GdkRectangle wa;
      gdk_monitor_get_workarea(primary, &wa);
      target_x = wa.x;
      target_y = wa.y;
      if (w > wa.width) {
        w = wa.width;
      }
      if (h > wa.height) {
        h = wa.height;
      }
    }
  }

  if (w > 0 && h > 0) {
    gtk_window_resize(self->window, w, h);
  }
  gtk_window_move(self->window, target_x, target_y);
  return FL_METHOD_RESPONSE(fl_method_success_response_new(nullptr));
}

// B5: hide/show the window without killing the process. A hidden worker keeps
// its pty + broker WS alive (still on the bus, still nudgeable) — hide is
// window-only, never a process kill.
static FlMethodResponse* handle_set_visible(MyApplication* self, FlValue* args) {
  gboolean visible = TRUE;
  if (args != nullptr && fl_value_get_type(args) == FL_VALUE_TYPE_BOOL) {
    visible = fl_value_get_bool(args);
  }
  if (self->window != nullptr) {
    if (visible) {
      // Restore the position captured at hide time so the window always
      // reappears where it was. Move before AND after present: the pre-show
      // move sets the hint some WMs honor, the post-present move enforces it on
      // the now-mapped window (WMs that dropped the unmapped move).
      if (self->has_saved_pos) {
        gtk_window_move(self->window, self->saved_x, self->saved_y);
      }
      gtk_widget_show(GTK_WIDGET(self->window));
      gtk_window_present(self->window);
      if (self->has_saved_pos) {
        gtk_window_move(self->window, self->saved_x, self->saved_y);
      }
    } else {
      // Capture the current position BEFORE hiding so show() can restore it.
      gtk_window_get_position(self->window, &self->saved_x, &self->saved_y);
      self->has_saved_pos = TRUE;
      gtk_widget_hide(GTK_WIDGET(self->window));
    }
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
  } else if (g_strcmp0(method, "setVisible") == 0) {
    response = handle_set_visible(self, args);
  } else if (g_strcmp0(method, "getGeometry") == 0) {
    response = handle_get_geometry(self);
  } else if (g_strcmp0(method, "applyGeometry") == 0) {
    response = handle_apply_geometry(self, args);
  } else {
    response = FL_METHOD_RESPONSE(fl_method_not_implemented_response_new());
  }

  g_autoptr(GError) error = nullptr;
  if (!fl_method_call_respond(method_call, response, &error)) {
    g_warning("Failed to respond to %s: %s", method, error->message);
  }
}

// Called when first Flutter frame received.
static void first_frame_cb(MyApplication* self, FlView* view) {
  GtkWidget* toplevel = gtk_widget_get_toplevel(GTK_WIDGET(view));
  gtk_widget_show(toplevel);
  // Position only after the window is mapped — several window managers drop a
  // move request issued while the window is still unmapped.
  if (self->has_target_position) {
    gtk_window_move(GTK_WINDOW(toplevel), self->target_x, self->target_y);
  }
}

// Implements GApplication::activate.
static void my_application_activate(GApplication* application) {
  MyApplication* self = MY_APPLICATION(application);
  GtkWindow* window =
      GTK_WINDOW(gtk_application_window_new(GTK_APPLICATION(application)));
  self->window = window;

  // Use a header bar when running in GNOME as this is the common style used
  // by applications and is the setup most users will be using (e.g. Ubuntu
  // desktop).
  // If running on X and not using GNOME then just use a traditional title bar
  // in case the window manager does more exotic layout, e.g. tiling.
  // If running on Wayland assume the header bar will work (may need changing
  // if future cases occur).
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
  // Always set the window title, header bar or not: it is what the taskbar /
  // pager and `wmctrl`-style tooling read.
  gtk_window_set_title(window, kDefaultTitle);

  gtk_window_set_default_size(window, 1280, 720);
  size_window_for_external_monitor(self, window);

  g_autoptr(FlDartProject) project = fl_dart_project_new();
  fl_dart_project_set_dart_entrypoint_arguments(
      project, self->dart_entrypoint_arguments);

  FlView* view = fl_view_new(project);
  GdkRGBA background_color;
  // Background defaults to black, override it here if necessary, e.g. #00000000
  // for transparent.
  gdk_rgba_parse(&background_color, "#000000");
  fl_view_set_background_color(view, &background_color);
  gtk_widget_show(GTK_WIDGET(view));
  gtk_container_add(GTK_CONTAINER(window), GTK_WIDGET(view));

  // Show the window when Flutter renders.
  // Requires the view to be realized so we can start rendering.
  g_signal_connect_swapped(view, "first-frame", G_CALLBACK(first_frame_cb),
                           self);
  gtk_widget_realize(GTK_WIDGET(view));

  fl_register_plugins(FL_PLUGIN_REGISTRY(view));

  // Method channel so Dart can update the window title and icon. Registered
  // after plugin registration so it shares the same engine messenger.
  g_autoptr(FlStandardMethodCodec) codec = fl_standard_method_codec_new();
  self->window_channel = fl_method_channel_new(
      fl_engine_get_binary_messenger(fl_view_get_engine(view)), kWindowChannel,
      FL_METHOD_CODEC(codec));
  fl_method_channel_set_method_call_handler(self->window_channel,
                                            window_method_call_cb, self,
                                            nullptr);

  gtk_widget_grab_focus(GTK_WIDGET(view));
}

// Implements GApplication::local_command_line.
static gboolean my_application_local_command_line(GApplication* application,
                                                  gchar*** arguments,
                                                  int* exit_status) {
  MyApplication* self = MY_APPLICATION(application);
  // Strip out the first argument as it is the binary name.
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

// Implements GApplication::startup.
static void my_application_startup(GApplication* application) {
  // MyApplication* self = MY_APPLICATION(object);

  // Perform any actions required at application startup.

  G_APPLICATION_CLASS(my_application_parent_class)->startup(application);
}

// Implements GApplication::shutdown.
static void my_application_shutdown(GApplication* application) {
  // MyApplication* self = MY_APPLICATION(object);

  // Perform any actions required at application shutdown.

  G_APPLICATION_CLASS(my_application_parent_class)->shutdown(application);
}

// Implements GObject::dispose.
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
  // Set the program name to the application ID, which helps various systems
  // like GTK and desktop environments map this running application to its
  // corresponding .desktop file. This ensures better integration by allowing
  // the application to be recognized beyond its binary name.
  g_set_prgname(APPLICATION_ID);

  return MY_APPLICATION(g_object_new(my_application_get_type(),
                                     "application-id", APPLICATION_ID, "flags",
                                     G_APPLICATION_NON_UNIQUE, nullptr));
}
