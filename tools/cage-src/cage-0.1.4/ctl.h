#ifndef CG_CTL_H
#define CG_CTL_H

#include <wayland-server-core.h>
#include "server.h"

bool cage_ctl_init(struct cg_server *server, struct wl_event_loop *loop);
void cage_ctl_finish(void);

#endif
