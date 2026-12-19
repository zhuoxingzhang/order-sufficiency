/* LD_PRELOAD for the ssh clients that keep the tunnels: lets several of them listen on the same local port, so that the kernel
   spreads the connections over them (SO_REUSEPORT), since one ssh process handles only as many messages as one core allows */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <sys/socket.h>
#include <netinet/in.h>
int bind(int fd, const struct sockaddr *a, socklen_t n) {
  static int (*real)(int, const struct sockaddr *, socklen_t);
  int one = 1;
  if (!real) real = dlsym(RTLD_NEXT, "bind");
  if (a && a->sa_family == AF_INET && ((const struct sockaddr_in *)a)->sin_port) setsockopt(fd, SOL_SOCKET, SO_REUSEPORT, &one, sizeof one);
  return real(fd, a, n);
}
