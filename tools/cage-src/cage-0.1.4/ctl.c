#define _POSIX_C_SOURCE 200112L
#include "config.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>
#include <wlr/util/log.h>

#include "ctl.h"

static int listen_fd = -1;
static struct wl_event_source *listen_source = NULL;
static struct cg_server *ctl_server = NULL;
static char socket_path[256];

static int
ctl_accept(int fd, uint32_t mask, void *data)
{
	struct cg_server *server = data;
	int cfd = accept(fd, NULL, NULL);
	if (cfd < 0) {
		return 0;
	}

	struct timeval tv = { .tv_sec = 0, .tv_usec = 200000 };
	setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
	setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

	char buf[64] = {0};
	ssize_t n = recv(cfd, buf, sizeof(buf) - 1, 0);
	if (n <= 0) {
		close(cfd);
		return 0;
	}
	while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ' || buf[n - 1] == '\t')) {
		buf[--n] = '\0';
	}

	const char *reply = "err\n";
	if (strcmp(buf, "off") == 0) {
		output_power_set(server, false);
		reply = "ok\n";
	} else if (strcmp(buf, "on") == 0) {
		output_power_set(server, true);
		reply = "ok\n";
	} else if (strcmp(buf, "status") == 0) {
		reply = "ok\n";
	}
	ssize_t ignored = send(cfd, reply, strlen(reply), MSG_NOSIGNAL);
	(void)ignored;
	close(cfd);
	return 0;
}

bool
cage_ctl_init(struct cg_server *server, struct wl_event_loop *loop)
{
	const char *path = getenv("FNTV_CAGE_CTL");
	if (!path || !path[0]) {
		return true;
	}
	if (strlen(path) >= sizeof(socket_path)) {
		wlr_log(WLR_ERROR, "FNTV_CAGE_CTL path too long");
		return false;
	}
	strcpy(socket_path, path);
	ctl_server = server;
	unlink(socket_path);

	int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
	if (fd < 0) {
		wlr_log_errno(WLR_ERROR, "Unable to create cage control socket");
		return false;
	}
	struct sockaddr_un addr = {0};
	addr.sun_family = AF_UNIX;
	strncpy(addr.sun_path, socket_path, sizeof(addr.sun_path) - 1);
	if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		wlr_log_errno(WLR_ERROR, "Unable to bind cage control socket %s", socket_path);
		close(fd);
		return false;
	}
	chmod(socket_path, 0600);
	if (listen(fd, 8) < 0) {
		wlr_log_errno(WLR_ERROR, "Unable to listen on cage control socket");
		close(fd);
		unlink(socket_path);
		return false;
	}
	listen_fd = fd;
	listen_source = wl_event_loop_add_fd(loop, fd, WL_EVENT_READABLE, ctl_accept, ctl_server);
	if (!listen_source) {
		close(fd);
		unlink(socket_path);
		listen_fd = -1;
		return false;
	}
	wlr_log(WLR_INFO, "Cage control socket ready at %s", socket_path);
	return true;
}

void
cage_ctl_finish(void)
{
	if (listen_source) {
		wl_event_source_remove(listen_source);
		listen_source = NULL;
	}
	if (listen_fd >= 0) {
		close(listen_fd);
		listen_fd = -1;
	}
	if (socket_path[0]) {
		unlink(socket_path);
		socket_path[0] = '\0';
	}
}
