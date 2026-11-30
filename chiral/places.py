"""Alt+Shift+→ Places: your favorite folders and the folders Chiral was in lately, on the right side.

Enter or a click moves the terminal you were in to that folder (a new split opens there instead when a
program is running in it). The button at the top adds the folder you are in to the favorites, or
removes it; the ✕ on a favorite (or Delete) removes that one. Kept in ~/.config/chiral/places.json and
shared by every window.
"""
import json
import os

from gi.repository import Gdk, GLib, Gtk, Pango

from . import config

PATH = os.path.join(config.CONFIG_DIR, 'places.json')
RECENT_MAX = 25


def load():
    try:
        with open(PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    return {key: [p for p in data.get(key, []) if isinstance(p, str)] for key in ('favorites', 'recent')}


def save(data):
    try:
        os.makedirs(config.CONFIG_DIR, exist_ok=True)
        tmp = PATH + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, PATH)
    except OSError:
        pass


def _clean(folder):
    return os.path.abspath(os.path.expanduser(folder)).rstrip('/') or '/'


def visit(folder):
    """A terminal was in `folder`: it goes to the top of the recent list (home and / are left out)."""
    if not folder or not os.path.isdir(folder):
        return
    folder = _clean(folder)
    if folder in ('/', _clean('~')):
        return
    data = load()
    if data['recent'][:1] == [folder]:
        return
    data['recent'] = ([folder] + [p for p in data['recent'] if p != folder])[:RECENT_MAX]
    save(data)


def set_favorite(folder, on):
    folder = _clean(folder)
    data = load()
    data['favorites'] = [p for p in data['favorites'] if p != folder]
    if on:
        data['favorites'].append(folder)
    save(data)


def _pretty(path):
    home = _clean('~')
    return '~' + path[len(home):] if path == home or path.startswith(home + '/') else path


class PlacesPanel(Gtk.EventBox):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.here = None
        self.get_style_context().add_class('chiral-panel')
        self.get_style_context().add_class('chiral-places')
        self.set_size_request(340, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for side in ('start', 'end', 'top', 'bottom'):
            getattr(box, 'set_margin_' + side)(10)
        self.add(box)

        title = Gtk.Label(xalign=0)
        title.set_markup('<b>Places</b>   <span alpha="60%">Alt+Shift+→</span>')
        box.pack_start(title, False, False, 0)

        self.here_label = Gtk.Label(xalign=0)
        self.here_label.set_ellipsize(Pango.EllipsizeMode.START)
        box.pack_start(self.here_label, False, False, 0)
        self.fav_button = Gtk.Button()
        self.fav_button.set_can_focus(False)
        self.fav_button.get_style_context().add_class('chiral-fav')
        self.fav_button.connect('clicked', lambda *_: self._toggle_here())
        box.pack_start(self.fav_button, False, False, 0)

        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.BROWSE)
        self.list.set_activate_on_single_click(True)
        self.list.connect('row-activated', lambda _l, row: self._go(row))
        self.list.connect('key-press-event', self._on_key)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.list)
        box.pack_start(scroll, True, True, 0)

        hint = Gtk.Label(label='Enter: go there · Delete: remove favorite · Esc: close', xalign=0)
        hint.get_style_context().add_class('dim-label')
        hint.set_line_wrap(True)
        box.pack_start(hint, False, False, 0)

    # --- filling ---
    def rebuild(self, here):
        self.here = _clean(here) if here else None
        data = load()
        favs = data['favorites']
        is_fav = self.here in favs
        self.here_label.set_markup('here: <b>%s</b>' % GLib.markup_escape_text(_pretty(self.here or '?')))
        self.fav_button.set_label('★  Remove from favorites' if is_fav else '☆  Add to favorites')
        self.fav_button.set_sensitive(self.here is not None)
        for row in self.list.get_children():
            self.list.remove(row)
        self._heading('Favorites' if favs else 'Favorites: none yet (add the folder you are in above)')
        for p in favs:
            self._row(p, favorite=True)
        recent = [p for p in data['recent'] if p not in favs and os.path.isdir(p)]
        self._heading('Recent' if recent else 'Recent: none yet')
        for p in recent:
            self._row(p, favorite=False)
        self.list.show_all()
        first = next((r for r in self.list.get_children() if getattr(r, 'path', None)), None)
        if first is not None:
            self.list.select_row(first)

    def _heading(self, text):
        row = Gtk.ListBoxRow()
        row.set_selectable(False)
        row.set_activatable(False)
        label = Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class('dim-label')
        label.set_margin_top(8)
        row.add(label)
        self.list.add(row)

    def _row(self, path, favorite):
        row = Gtk.ListBoxRow()
        row.path, row.favorite = path, favorite
        line = Gtk.Box(spacing=6)
        text = Gtk.Label(xalign=0)
        text.set_ellipsize(Pango.EllipsizeMode.START)
        missing = '' if os.path.isdir(path) else '  <span alpha="60%">(missing)</span>'
        text.set_markup('%s<b>%s</b>%s\n<span alpha="60%%" size="small">%s</span>' % (
            '★ ' if favorite else '', GLib.markup_escape_text(os.path.basename(path) or path), missing,
            GLib.markup_escape_text(_pretty(path))))
        line.pack_start(text, True, True, 0)
        if favorite:
            remove = Gtk.Button(label='✕')
            remove.set_relief(Gtk.ReliefStyle.NONE)
            remove.set_can_focus(False)
            remove.set_tooltip_text('remove from favorites')
            remove.connect('clicked', lambda *_: self._remove(path))
            line.pack_end(remove, False, False, 0)
        row.add(line)
        self.list.add(row)

    # --- actions ---
    def focus(self):
        row = self.list.get_selected_row()
        (row or self.list).grab_focus()

    def _go(self, row):
        path = getattr(row, 'path', None)
        if path:
            self.win.go_to_place(path)

    def _toggle_here(self):
        if not self.here:
            return
        on = self.here not in load()['favorites']
        set_favorite(self.here, on)
        self.win.toast(('added to favorites: %s' if on else 'removed from favorites: %s') % _pretty(self.here))
        self.rebuild(self.here)
        self.focus()

    def _remove(self, path):
        set_favorite(path, False)
        self.win.toast('removed from favorites: %s' % _pretty(path))
        self.rebuild(self.here)
        self.focus()

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Delete:
            row = self.list.get_selected_row()
            if row is not None and getattr(row, 'favorite', False):
                self._remove(row.path)
            return True
        return False
