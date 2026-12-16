package com.sakorio.pos;

import static org.junit.Assert.*;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.Random;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.Test;

public class PrinterIoTest {
    @Test public void slowConnectionDoesNotBlockAnotherPrinterOrInterleaveSameDevice() throws Exception {
        PrinterIo io = new PrinterIo();
        CountDownLatch connecting = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        CountDownLatch same = new CountDownLatch(1);
        CountDownLatch other = new CountDownLatch(1);
        CountDownLatch disconnected = new CountDownLatch(1);
        try {
            io.submit("A", () -> {
                connecting.countDown();
                try { release.await(); } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
            });
            assertTrue(connecting.await(2, TimeUnit.SECONDS));
            io.submit("A", same::countDown);
            io.submit("B", other::countDown);
            io.disconnectAll(id -> {}, disconnected::countDown);
            assertTrue(other.await(1, TimeUnit.SECONDS));
            assertEquals(1, same.getCount());
            assertEquals(1, disconnected.getCount());
            release.countDown();
            assertTrue(disconnected.await(2, TimeUnit.SECONDS));
            assertEquals(0, same.getCount());
        } finally {
            release.countDown();
            io.close();
        }
    }

    @Test public void receiptBytesAreUnchangedWithOneFlushAndNoArtificialWait() throws Exception {
        class Sink extends ByteArrayOutputStream {
            int flushes;
            @Override public void flush() { flushes++; }
            @Override public void write(byte[] data, int start, int count) {
                assertTrue(count <= 1024);
                super.write(data, start, count);
            }
        }
        for (int length : new int[]{1, 1024, 19939, 33075, 100000}) {
            byte[] data = new byte[length];
            new Random(42).nextBytes(data);
            Sink sink = new Sink();
            long start = System.nanoTime();
            PrinterIo.write(sink, data);
            assertTrue(System.nanoTime() - start < TimeUnit.MILLISECONDS.toNanos(500));
            assertArrayEquals(data, sink.toByteArray());
            assertEquals(1, sink.flushes);
        }
    }

    @Test(expected = IOException.class)
    public void disconnectDoesNotReturnSuccess() throws Exception {
        PrinterIo.write(new OutputStream() {
            @Override public void write(int b) throws IOException { throw new IOException("offline"); }
        }, new byte[20]);
    }
}
